"""
Crawls that run as a chain of short batches, for serverless hosting (Vercel).

A serverless function stops after a few minutes, but crawling a large site takes much
longer. So the crawl keeps its place in the ``crawl_progress`` table: each batch claims
the crawl, visits pages until its time budget runs out (indexing each page straight
away), saves the queue and asks a fresh function to run the next batch. A batch that
dies keeps nothing locked for long: its claim expires and the daily cron, or the
dashboard's progress check, picks the crawl up again. Each batch runs inside the
request that started it, so it never depends on work done after a response.
"""
import asyncio
import hashlib
import hmac
import re
import ssl
import time
from datetime import datetime, timedelta
from typing import Awaitable, Callable, List, Optional
from urllib.parse import urlparse

import aiohttp
import certifi
import httpx
from fastapi import Request
from loguru import logger

from app.config import settings
from app.database import get_database
from app.services.crawler import CRAWLER_USER_AGENT, CrawlerService, clean_url, no_pages_message
from app.services.indexer import IndexerService

MAX_FAILED_BATCHES = 3        # failed or cut-off batches in a row before the crawl gives up
SAVE_EVERY = 10               # pages between saves, so a batch cut off mid-way loses little
HANDOVER_WAIT_SECONDS = 3


def crawl_key(job_id: str) -> str:
    """Secret that lets one batch start the next (signed with JWT_SECRET)."""
    return hmac.new(settings.JWT_SECRET.encode(), f"crawl:{job_id}".encode(), hashlib.sha256).hexdigest()


def public_base_url(request: Request) -> str:
    """The address this server was reached at, e.g. https://webchat.vercel.app."""
    proto = (request.headers.get("x-forwarded-proto") or request.url.scheme).split(",")[0].strip()
    host = request.headers.get("x-forwarded-host") or request.headers.get("host") or request.url.netloc
    return f"{proto}://{host.split(',')[0].strip()}"


async def start_batched_crawl(
    job_id: str,
    site_url: str,
    site_id: Optional[str],
    max_pages: int,
    include_patterns: Optional[List[str]],
    exclude_patterns: Optional[List[str]],
    self_url: str,
):
    """Record a new crawl so batches can pick it up."""
    db = await get_database()
    await db.create_crawl_progress(
        job_id, site_id, clean_url(site_url), max_pages or settings.MAX_PAGES,
        include_patterns or [], exclude_patterns or [], self_url,
    )


async def run_batch(job_id: str) -> str:
    """Crawl one batch. Returns "continue", "done" or "busy" (another batch holds the crawl)."""
    db = await get_database()
    state = await db.claim_crawl_progress(job_id, lease_seconds=settings.CRAWL_BATCH_SECONDS + 90)
    if not state:
        return "busy"

    token = state["lease_token"]
    attempts = state["failures"]           # failed or cut-off batches in a row, this one included
    site_id = state["site_id"]
    max_pages = state["max_pages"]
    queue: List[str] = list(state["queue"])
    visited = set(state["visited"])
    crawled, indexed = state["pages_crawled"], state["pages_indexed"]
    errors: List[str] = []

    if attempts > MAX_FAILED_BATCHES:
        await _finish(db, job_id, token, site_id, crawled, indexed, "Crawl stopped: the last batches did not finish")
        return "done"
    try:
        include = [re.compile(p) for p in state["include_patterns"]] or None
        exclude = [re.compile(p) for p in state["exclude_patterns"]] or None
    except re.error as e:
        await _finish(db, job_id, token, site_id, 0, 0, f"Invalid include or exclude pattern: {e}")
        return "done"
    start = urlparse(state["start_url"])
    base_domain = f"{start.scheme}://{start.netloc}"

    async def save(release: bool) -> bool:
        # A batch that ends normally resets the attempt count; a mid-batch save keeps it,
        # so a batch the platform kills after this point still counts as failed
        return await db.save_crawl_progress(
            job_id, token, queue=queue[: max_pages * 10], visited=list(visited),
            pages_crawled=crawled, pages_indexed=indexed,
            failures=0 if release else attempts, release=release,
        )

    deadline = time.monotonic() + settings.CRAWL_BATCH_SECONDS
    crawler = CrawlerService()
    indexer = IndexerService()
    try:
        ssl_context = ssl.create_default_context(cafile=certifi.where())
        async with aiohttp.ClientSession(
            timeout=aiohttp.ClientTimeout(total=30),
            headers={"User-Agent": CRAWLER_USER_AGENT},
            connector=aiohttp.TCPConnector(ssl=ssl_context),
        ) as session:
            if not state["sitemap_read"]:
                queued = set(queue)
                for url in await crawler._sitemap_urls(session, base_domain, limit=max_pages * 4):
                    if url not in queued:
                        queue.append(url)
                        queued.add(url)

            since_save = 0
            while queue and crawled < max_pages and time.monotonic() < deadline:
                # Fetch the next group of pages at the same time
                wave = crawler.next_wave(queue, visited, include, exclude)
                if not wave:
                    break
                fetched = []
                for url, page in zip(wave, await crawler.fetch_many(session, wave)):
                    if not page or crawled >= max_pages:
                        continue
                    crawled += 1
                    fetched.append(page)
                    queued = set(queue)
                    for link in crawler._extract_links(page["html"], base_domain, url):
                        if link not in visited and link not in queued:
                            queue.append(link)
                            queued.add(link)
                    logger.info(f"Crawled: {url} ({crawled}/{max_pages})")
                if fetched:
                    try:                    # one bad group never stops the crawl
                        stats = await indexer.index_pages(fetched, site_id=site_id)
                        indexed += stats["indexed_pages"]
                    except Exception as e:
                        errors.append(f"Error indexing {len(fetched)} pages: {e}")
                        logger.error(errors[-1])
                    await db.update_crawl_job(job_id, pages_crawled=crawled, pages_indexed=indexed)
                since_save += len(wave)
                if since_save >= SAVE_EVERY:
                    since_save = 0
                    if not await save(release=False):
                        logger.warning(f"Crawl {job_id}: another batch took over, stopping this one")
                        return "busy"
                await asyncio.sleep(settings.CRAWL_DELAY)
    except Exception as e:
        logger.error(f"Crawl batch for job {job_id} failed ({attempts}/{MAX_FAILED_BATCHES}): {e}")
        if not await save(release=False):
            return "busy"
        await db.release_crawl_progress(job_id, token)
        return "continue"

    errors = crawler.errors + errors
    if not crawled:
        for message in errors[:3]:       # kept on the job, so the last batch can explain a failure
            await db.update_crawl_job(job_id, error=message)
    if not queue or crawled >= max_pages:
        await _finish(db, job_id, token, site_id, crawled, indexed)
        return "done"
    if not await save(release=True):
        logger.warning(f"Crawl {job_id}: another batch took over")
        return "busy"
    return "continue"


async def _finish(db, job_id: str, token: Optional[str], site_id: Optional[str], crawled: int, indexed: int,
                  error: Optional[str] = None):
    """Close the crawl job, unless another batch took the crawl over in the meantime."""
    if not await db.finish_crawl_progress(job_id, token):
        return
    ok = crawled > 0
    if not ok and error is None:
        job = await db.get_crawl_job(job_id) or {}
        error = no_pages_message(job.get("errors") or [])
    await db.update_crawl_job(
        job_id, status="completed" if ok else "failed",
        pages_crawled=crawled, pages_indexed=indexed, error=None if ok else error,
    )
    if site_id:
        await db.update_site(site_id, {"status": "ready" if ok else "failed"})
    logger.info(f"Batched crawl {job_id} finished: {crawled} pages, {indexed} indexed")


async def hand_over(job_id: str, self_url: Optional[str]):
    """Start the next batch in a fresh function.

    The batch endpoint answers only when its batch is done, so this waits a few
    seconds: an error answer means the hand-over failed; no answer yet means the
    request arrived and the batch is running.
    """
    if not self_url:
        return
    try:
        async with httpx.AsyncClient(timeout=httpx.Timeout(15, read=HANDOVER_WAIT_SECONDS)) as client:
            response = await client.post(
                f"{self_url.rstrip('/')}/api/crawl/batch/{job_id}",
                headers={"X-Crawl-Key": crawl_key(job_id)},
            )
            if response.status_code >= 300:
                logger.warning(f"Next crawl batch for {job_id} not started: HTTP {response.status_code}")
    except httpx.ReadTimeout:
        pass
    except Exception as e:
        logger.warning(f"Next crawl batch for {job_id} not started: {e}")


async def run_and_continue(job_id: str) -> str:
    """Run one batch, then hand the crawl to the next one until it is done."""
    result = await run_batch(job_id)
    if result == "continue":
        db = await get_database()
        state = await db.get_crawl_progress(job_id)
        await hand_over(job_id, state and state["self_url"])
    return result


async def launch_batched_crawl(
    request: Request,
    job_id: str,
    site_url: str,
    site_id: Optional[str],
    max_pages: int,
    include_patterns: Optional[List[str]] = None,
    exclude_patterns: Optional[List[str]] = None,
):
    """Start a crawl job as batches; the first batch runs in its own function."""
    base_url = public_base_url(request)
    await start_batched_crawl(job_id, site_url, site_id, max_pages, include_patterns, exclude_patterns, base_url)
    await hand_over(job_id, base_url)


async def start_crawl(
    background_tasks,
    request: Request,
    job_id: str,
    site_url: str,
    site_id: Optional[str],
    max_pages: int,
    include_patterns: Optional[List[str]] = None,
    exclude_patterns: Optional[List[str]] = None,
    *,
    run_here: Callable[[], Awaitable],
):
    """Start a crawl job the way the hosting allows.

    On serverless hosting the crawl runs as a chain of batches; on a normal server
    ``run_here`` (the whole crawl, no arguments) runs in this process after the response.
    """
    if settings.SERVERLESS:
        await launch_batched_crawl(
            request, job_id, site_url, site_id, max_pages, include_patterns, exclude_patterns
        )
    else:
        background_tasks.add_task(run_here)


async def look_after_running_crawl(job: dict, base_url: str):
    """Keep a running batched crawl going: restart it when no batch works on it, and
    close a job that never got its progress row (its start failed half way).
    Does nothing on a normal server, where a crawl runs in one go."""
    if not settings.SERVERLESS:
        return
    db = await get_database()
    state = await db.crawl_batch_state(job["_id"])
    if state == "stalled":
        progress = await db.get_crawl_progress(job["_id"])
        await hand_over(job["_id"], (progress or {}).get("self_url") or base_url)
    elif state == "missing":
        updated = job.get("updated_at") or job.get("created_at")
        if updated and updated < datetime.utcnow() - timedelta(minutes=5):
            await db.update_crawl_job(job["_id"], status="failed", error="Crawl did not start")
            if job.get("site_id"):
                await db.update_site(job["site_id"], {"status": "failed"})
