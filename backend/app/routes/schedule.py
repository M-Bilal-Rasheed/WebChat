"""
API routes for scheduled crawling management.
"""
from datetime import datetime
from typing import Optional
from functools import partial

from fastapi import APIRouter, Depends, HTTPException, BackgroundTasks, Request
from app.config import settings
from loguru import logger

from app.database import get_database
from app.routes.auth import get_current_user, require_site_manager
from app.services.crawler import CrawlerService, no_pages_message
from app.services.indexer import IndexerService
from app.services.batch_crawl import look_after_running_crawl, public_base_url, start_crawl
from app.services.scheduler import get_scheduler, valid_cron
from app.models.schemas import (
    CrawlScheduleConfig,
    CrawlScheduleUpdate,
    CrawlScheduleResponse,
    CrawlHistoryResponse,
    CrawlHistoryItem,
    CrawlNowRequest,
)

router = APIRouter(tags=["Schedule"], dependencies=[Depends(require_site_manager)])


async def _execute_crawl_job(
    site_url: str,
    site_id: str,
    max_pages: int,
    include_patterns: list,
    exclude_patterns: list,
    trigger: str = "manual"
) -> str:
    """Execute a crawl job and return job_id."""
    db = await get_database()
    
    job_id = await db.create_scheduled_crawl_job(
        site_id=site_id,
        target_url=site_url,
        trigger=trigger
    )
    
    crawler = CrawlerService()
    
    try:
        pages = await crawler.crawl(
            start_url=site_url,
            max_pages=max_pages,
            include_patterns=include_patterns,
            exclude_patterns=exclude_patterns,
            job_id=job_id,
        )
        
        if pages:
            indexer = IndexerService()
            stats = await indexer.index_pages(pages, job_id=job_id, site_id=site_id)
            indexed_count = stats["indexed_pages"]
            
            await db.update_crawl_job(
                job_id=job_id,
                status="completed",
                pages_crawled=len(pages),
                pages_indexed=indexed_count
            )
            
        else:
            await db.update_crawl_job(
                job_id=job_id,
                status="failed",
                error=no_pages_message(crawler.get_stats().get("error_messages", []))
            )
        
        await db.update_site(site_id, {"status": "ready" if pages else "failed"})
        logger.info(f"Crawl job {job_id} completed for site {site_id}")
        
    except Exception as e:
        logger.error(f"Crawl job {job_id} failed: {e}")
        await db.update_crawl_job(
            job_id=job_id,
            status="failed",
            error=str(e)
        )
        await db.update_site(site_id, {"status": "failed"})
    
    return job_id


@router.get("/api/sites/{site_id}/crawl-schedule", response_model=CrawlScheduleResponse)
async def get_crawl_schedule(
    site_id: str,
    current_user: dict = Depends(get_current_user)
):
    """Get crawl schedule configuration for a site."""
    db = await get_database()
    
    site = await db.get_site(site_id)
    if not site:
        raise HTTPException(status_code=404, detail="Site not found")
    
    schedule_config = await db.get_crawl_schedule(site_id)
    running_job = await db.get_running_crawl_job(site_id)
    
    history = await db.get_crawl_history(site_id, limit=1)
    last_status = history[0]["status"] if history else None
    
    scheduler = get_scheduler()
    next_run = scheduler.get_next_run(site_id)
    
    if schedule_config and next_run:
        schedule_config["next_crawl_at"] = next_run
    
    return CrawlScheduleResponse(
        site_id=site_id,
        schedule=CrawlScheduleConfig(**schedule_config) if schedule_config else CrawlScheduleConfig(),
        is_crawling=running_job is not None,
        last_crawl_status=last_status
    )


@router.put("/api/sites/{site_id}/crawl-schedule", response_model=CrawlScheduleResponse)
async def update_crawl_schedule(
    site_id: str,
    update: CrawlScheduleUpdate,
    current_user: dict = Depends(get_current_user)
):
    """Update crawl schedule configuration for a site."""
    db = await get_database()
    
    site = await db.get_site(site_id)
    if not site:
        raise HTTPException(status_code=404, detail="Site not found")
    
    current_schedule = await db.get_crawl_schedule(site_id) or {}
    
    update_data = update.model_dump(exclude_unset=True)
    for key, value in update_data.items():
        current_schedule[key] = value
    
    if update.frequency == "custom" and not update.custom_cron:
        if not current_schedule.get("custom_cron"):
            raise HTTPException(
                status_code=400,
                detail="Custom cron expression required for custom frequency"
            )

    if current_schedule.get("frequency") == "custom" and not valid_cron(current_schedule.get("custom_cron")):
        raise HTTPException(
            status_code=400,
            detail="This custom schedule is not valid. Use five parts, for example 0 2 * * 1 (Mondays at 2 AM)."
        )
    
    await db.update_crawl_schedule(site_id, current_schedule)
    
    scheduler = get_scheduler()
    site_url = site.get("url")
    
    if current_schedule.get("enabled"):
        next_run = await scheduler.add_crawl_schedule(site_id, current_schedule, site_url)
        current_schedule["next_crawl_at"] = next_run
        await db.update_crawl_schedule(site_id, current_schedule)
    else:
        scheduler.remove_crawl_schedule(site_id)
        current_schedule["next_crawl_at"] = None
        await db.update_crawl_schedule(site_id, current_schedule)
    
    running_job = await db.get_running_crawl_job(site_id)
    history = await db.get_crawl_history(site_id, limit=1)
    last_status = history[0]["status"] if history else None
    
    return CrawlScheduleResponse(
        site_id=site_id,
        schedule=CrawlScheduleConfig(**current_schedule),
        is_crawling=running_job is not None,
        last_crawl_status=last_status
    )


@router.post("/api/sites/{site_id}/crawl-now")
async def trigger_crawl_now(
    site_id: str,
    background_tasks: BackgroundTasks,
    request: Request,
    body: Optional[CrawlNowRequest] = None,
    current_user: dict = Depends(get_current_user)
):
    """Trigger an immediate crawl for a site.

    max_pages in the body sets the pages for this crawl and is kept as the site's page count;
    without it the last page count is used (the one the site was added or last crawled with).
    """
    db = await get_database()
    
    site = await db.get_site(site_id)
    if not site:
        raise HTTPException(status_code=404, detail="Site not found")
    
    if (site.get("url") or "").startswith("docs://"):
        raise HTTPException(status_code=400, detail="This chatbot uses uploaded documents only; there is no website to crawl.")

    running_job = await db.get_running_crawl_job(site_id)
    if running_job:
        raise HTTPException(
            status_code=409,
            detail="A crawl is already running for this site"
        )
    
    site_url = site.get("url")
    schedule_config = await db.get_crawl_schedule(site_id) or {}
    
    if body and body.max_pages:
        max_pages = body.max_pages
        await db.update_crawl_schedule(site_id, {"max_pages": max_pages})
    else:
        max_pages = schedule_config.get("max_pages") or 50
    include_patterns = schedule_config.get("include_patterns", [])
    exclude_patterns = schedule_config.get("exclude_patterns", [])
    
    job_id = await db.create_scheduled_crawl_job(
        site_id=site_id,
        target_url=site_url,
        trigger="manual"
    )
    
    await start_crawl(
        background_tasks, request, job_id, site_url, site_id, max_pages, include_patterns, exclude_patterns,
        run_here=partial(
            _run_crawl_background,
            job_id=job_id,
            site_url=site_url,
            site_id=site_id,
            max_pages=max_pages,
            include_patterns=include_patterns,
            exclude_patterns=exclude_patterns,
        ),
    )
    
    return {
        "success": True,
        "job_id": job_id,
        "message": "Crawl started"
    }


async def _run_crawl_background(
    job_id: str,
    site_url: str,
    site_id: str,
    max_pages: int,
    include_patterns: list,
    exclude_patterns: list
):
    """Background task to run the crawl."""
    db = await get_database()
    crawler = CrawlerService()
    
    try:
        pages = await crawler.crawl(
            start_url=site_url,
            max_pages=max_pages,
            include_patterns=include_patterns,
            exclude_patterns=exclude_patterns,
            job_id=job_id,
        )
        
        indexed_count = 0
        if pages:
            indexer = IndexerService()
            stats = await indexer.index_pages(pages, job_id=job_id, site_id=site_id)
            indexed_count = stats["indexed_pages"]
        
        await db.update_crawl_job(
            job_id=job_id,
            status="completed" if pages else "failed",
            pages_crawled=len(pages) if pages else 0,
            pages_indexed=indexed_count,
            error=None if pages else no_pages_message(crawler.get_stats().get("error_messages", []))
        )
        
        await db.update_site(site_id, {"status": "ready" if pages else "failed"})
        logger.info(f"Manual crawl job {job_id} completed for site {site_id}")
        
    except Exception as e:
        logger.error(f"Manual crawl job {job_id} failed: {e}")
        await db.update_crawl_job(
            job_id=job_id,
            status="failed",
            error=str(e)
        )
        await db.update_site(site_id, {"status": "failed"})


@router.get("/api/sites/{site_id}/crawl-history", response_model=CrawlHistoryResponse)
async def get_crawl_history(
    site_id: str,
    limit: int = 10,
    current_user: dict = Depends(get_current_user)
):
    """Get crawl history for a site."""
    db = await get_database()
    
    site = await db.get_site(site_id)
    if not site:
        raise HTTPException(status_code=404, detail="Site not found")
    
    history = await db.get_crawl_history(site_id, limit=limit)
    
    history_items = [CrawlHistoryItem(**item) for item in history]
    
    return CrawlHistoryResponse(
        site_id=site_id,
        history=history_items,
        total=len(history_items)
    )


@router.get("/api/sites/{site_id}/crawl-status")
async def get_crawl_status(
    site_id: str,
    request: Request,
    current_user: dict = Depends(get_current_user)
):
    """Get current crawl status for a site."""
    db = await get_database()
    
    site = await db.get_site(site_id)
    if not site:
        raise HTTPException(status_code=404, detail="Site not found")
    
    running_job = await db.get_running_crawl_job(site_id)
    
    if running_job:
        await look_after_running_crawl(running_job, public_base_url(request))
        return {
            "is_crawling": True,
            "job_id": running_job.get("_id"),
            "status": running_job.get("status"),
            "pages_crawled": running_job.get("pages_crawled", 0),
            "started_at": running_job.get("created_at")
        }
    
    history = await db.get_crawl_history(site_id, limit=1)
    last_job = history[0] if history else None
    
    return {
        "is_crawling": False,
        "last_crawl": last_job
    }
