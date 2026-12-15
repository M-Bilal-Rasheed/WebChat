"""
Crawl speed: pages are fetched CRAWL_CONCURRENCY at a time, and the CRAWL_DELAY pause comes once per
group, not after every page. Before this, a 10-page crawl of a site with many empty (JavaScript-only)
pages fetched 45 pages one by one and waited 1 s after each: 78 s. Now it takes about 18 s.
"""
import asyncio
import time

import pytest

from app.config import settings
from app.services import crawler as crawler_module
from app.services.crawler import CrawlerService

SITE = "https://shop.example"
# 3 of every 4 pages are empty shells (skipped), like a menu rendered by JavaScript
URLS = [f"{SITE}/p{i}" for i in range(20)]


def _kept(url: str) -> bool:
    return int(url.rsplit("p", 1)[1]) % 4 == 0


@pytest.fixture
def fake_site(monkeypatch):
    running = {"now": 0, "most": 0}
    pauses = []
    real_sleep = asyncio.sleep     # crawler.asyncio is the same module, so keep the real one

    async def fetch(self, session, url):
        running["now"] += 1
        running["most"] = max(running["most"], running["now"])
        await real_sleep(0.2)
        running["now"] -= 1
        if not _kept(url):
            return None
        return {"url": url, "title": url, "content": "x" * 200, "html": "<p>no links</p>", "metadata": {}}

    async def no_sitemap(self, session, base, limit):
        return URLS[1:]

    async def pause(seconds, *a, **k):
        pauses.append(seconds)
        return await real_sleep(0)

    monkeypatch.setattr(CrawlerService, "_fetch_page", fetch)
    monkeypatch.setattr(CrawlerService, "_sitemap_urls", no_sitemap)
    monkeypatch.setattr(crawler_module.asyncio, "sleep", pause)
    monkeypatch.setattr(settings, "CRAWL_CONCURRENCY", 5)
    monkeypatch.setattr(settings, "CRAWL_DELAY", 1.0)
    return running, pauses


@pytest.mark.asyncio
async def test_pages_are_fetched_in_groups_and_the_pause_comes_once_per_group(fake_site):
    running, pauses = fake_site
    start = time.monotonic()
    pages = await CrawlerService().crawl(f"{SITE}/p0", max_pages=5)

    assert [p["url"] for p in pages] == [u for u in URLS if _kept(u)]
    assert running["most"] == 5                      # five pages at the same time
    assert len(pauses) == 4                          # 20 pages = 4 groups, not 20 pauses
    assert time.monotonic() - start < 2              # one by one this would be 20 x 0.2 s = 4 s


@pytest.mark.asyncio
async def test_the_crawl_never_keeps_more_pages_than_asked(fake_site):
    pages = await CrawlerService().crawl(f"{SITE}/p0", max_pages=2)
    assert len(pages) == 2
