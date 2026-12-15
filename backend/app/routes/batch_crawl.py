"""
Endpoints that keep batched crawls going on serverless hosting (Vercel).

- ``POST /api/crawl/batch/{job_id}``: one batch asks for the next (signed with JWT_SECRET).
- ``GET /api/cron/crawl``: Vercel Cron, once a day. Restarts crawls whose batch died and
  starts the re-crawls that are due by each site's schedule.
"""
import asyncio
import hmac
from datetime import datetime, timezone

from fastapi import APIRouter, Header, HTTPException, Request
from loguru import logger

from app.config import settings
from app.database import get_database
from app.services.batch_crawl import (
    crawl_key,
    hand_over,
    look_after_running_crawl,
    public_base_url,
    run_and_continue,
    start_batched_crawl,
)
from app.services.scheduler import get_scheduler

router = APIRouter(tags=["Crawl"])


@router.post("/api/crawl/batch/{job_id}")
async def run_crawl_batch(job_id: str, x_crawl_key: str = Header(default="")):
    """Run one batch inside this request (the caller does not wait for the answer)."""
    if not hmac.compare_digest(x_crawl_key, crawl_key(job_id)):
        raise HTTPException(status_code=403, detail="Invalid crawl key")
    return {"job_id": job_id, "result": await run_and_continue(job_id)}


def _due(schedule: dict, last_started) -> bool:
    """Whether a site's re-crawl is due: its schedule fired since the last crawl started."""
    if last_started is None:
        return True
    trigger = get_scheduler()._get_trigger(schedule.get("frequency", "weekly"), schedule.get("custom_cron"))
    if trigger is None:
        return False
    if last_started.tzinfo is None:
        last_started = last_started.replace(tzinfo=timezone.utc)
    next_run = trigger.get_next_fire_time(None, last_started)
    return next_run is not None and next_run <= datetime.now(timezone.utc)


@router.get("/api/cron/crawl")
async def crawl_cron(request: Request, authorization: str = Header(default="")):
    if not settings.CRON_SECRET or not hmac.compare_digest(authorization, f"Bearer {settings.CRON_SECRET}"):
        raise HTTPException(status_code=401, detail="Unauthorized")
    db = await get_database()
    base_url = public_base_url(request)

    stalled = await db.get_stalled_crawls()
    await asyncio.gather(*(hand_over(c["job_id"], c["self_url"] or base_url) for c in stalled))

    new_jobs = []
    for site in await db.get_sites_with_schedules():
        site_id = site["site_id"]
        running = await db.get_running_crawl_job(site_id)
        if running:
            await look_after_running_crawl(running, base_url)   # closes a job whose start failed
            continue
        history = await db.get_crawl_history(site_id, limit=1)
        schedule = site.get("crawl_schedule") or {}
        if not _due(schedule, history[0]["started_at"] if history else None):
            continue
        job_id = await db.create_scheduled_crawl_job(site_id=site_id, target_url=site["url"], trigger="scheduled")
        await start_batched_crawl(
            job_id, site["url"], site_id, schedule.get("max_pages", 50),
            schedule.get("include_patterns", []), schedule.get("exclude_patterns", []), base_url,
        )
        new_jobs.append(job_id)
    await asyncio.gather(*(hand_over(job_id, base_url) for job_id in new_jobs))

    logger.info(f"Crawl cron: {len(stalled)} crawl(s) resumed, {len(new_jobs)} scheduled crawl(s) started")
    return {"resumed": len(stalled), "started": len(new_jobs)}
