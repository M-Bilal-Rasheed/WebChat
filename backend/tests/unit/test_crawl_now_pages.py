"""
"Crawl now" takes the pages to crawl. Left empty, it crawls as many pages as last time (the count the
site was added with, or the last one typed); a new number is used and becomes the count for next time.
The old "Re-crawl" button (which crawled without the site, so the site stayed "Failed") is gone.
"""
import pathlib
from unittest.mock import AsyncMock, patch

import pytest

ROOT = pathlib.Path(__file__).resolve().parents[3]
SITE = "kababjees01"


@pytest.fixture
async def owner(client, mock_db, monkeypatch):
    from app.routes.auth import limiter
    limiter.reset()                                   # signup is limited per minute across the whole run

    async def this_db():
        return mock_db
    monkeypatch.setattr("app.routes.schedule.get_database", this_db)
    res = await client.post("/api/auth/signup", json={"name": "Sara Malik", "email": "sara@example.com", "password": "Kestrel#Owner2026"})
    user_id = res.json()["user"]["id"]
    await mock_db.create_site({"site_id": SITE, "url": "https://kababjeesfriedchicken.com", "name": "Kababjees", "user_id": user_id, "config": {}})
    monkeypatch.setattr(mock_db, "get_running_crawl_job", AsyncMock(return_value=None), raising=False)
    return {"Authorization": f"Bearer {res.json()['access_token']}"}


@pytest.fixture
def started():
    """Record the pages each crawl starts with, without crawling."""
    with patch("app.routes.schedule.start_crawl", new=AsyncMock()) as start:
        yield lambda: start.await_args.args[5]


@pytest.mark.asyncio
async def test_empty_pages_crawls_as_many_as_last_time(client, mock_db, owner, started):
    await mock_db.update_crawl_schedule(SITE, {"max_pages": 10})      # the site was added with 10 pages
    res = await client.post(f"/api/sites/{SITE}/crawl-now", headers=owner)
    assert res.status_code == 200
    assert started() == 10


@pytest.mark.asyncio
async def test_a_new_page_count_is_used_and_kept_for_next_time(client, mock_db, owner, started):
    await mock_db.update_crawl_schedule(SITE, {"max_pages": 10, "enabled": True, "frequency": "weekly"})
    res = await client.post(f"/api/sites/{SITE}/crawl-now", headers=owner, json={"max_pages": 30})
    assert res.status_code == 200
    assert started() == 30

    schedule = await mock_db.get_crawl_schedule(SITE)
    assert schedule["max_pages"] == 30
    assert schedule["enabled"] is True and schedule["frequency"] == "weekly"   # the rest of the schedule is kept

    await client.post(f"/api/sites/{SITE}/crawl-now", headers=owner, json={})
    assert started() == 30


@pytest.mark.asyncio
@pytest.mark.parametrize("pages", [0, -5, 1001])
async def test_impossible_page_counts_are_refused(client, owner, started, pages):
    res = await client.post(f"/api/sites/{SITE}/crawl-now", headers=owner, json={"max_pages": pages})
    assert res.status_code == 422


@pytest.mark.asyncio
async def test_a_site_without_a_saved_count_crawls_50(client, owner, started):
    await client.post(f"/api/sites/{SITE}/crawl-now", headers=owner)
    assert started() == 50


@pytest.mark.asyncio
async def test_adding_a_site_remembers_its_page_count(client, mock_db, owner):
    with patch("app.routes.embed.start_crawl", new=AsyncMock()):
        res = await client.post("/api/embed/setup", headers=owner, json={"url": "https://kestrelphysio.com", "name": "Kestrel", "max_pages": 12})
    assert res.status_code == 200
    schedule = await mock_db.get_crawl_schedule(res.json()["site_id"])
    assert schedule["max_pages"] == 12


def test_the_dashboard_has_a_pages_field_by_crawl_now_and_no_recrawl_button():
    html = (ROOT / "frontend" / "index.html").read_text(encoding="utf-8")
    app = (ROOT / "frontend" / "js" / "app.js").read_text(encoding="utf-8")
    assert 'id="recrawl-site"' not in html and "recrawlSite" not in app
    assert 'id="crawl-now-pages"' in app
    block = app[app.index("async function triggerCrawlNow"):app.index("function setCrawlNowPagesPlaceholder")]
    assert "max_pages: pages" in block and "/crawl-now" in block


def test_the_numbers_at_the_top_update_when_a_crawl_ends():
    """Status, pages and indexed at the top of a site were only filled when the site was opened, so after
    "Crawl now" they stayed "Running 0 0" until a reload. Now every status check while crawling, and the
    end of the crawl, reads the site again and shows it."""
    app = (ROOT / "frontend" / "js" / "app.js").read_text(encoding="utf-8")
    poll = app[app.index("function startCrawlStatusPolling"):app.index("async function loadCrawlHistory")]
    assert "refreshDetailStats(siteId)" in poll                               # live while crawling
    assert "refreshDetailStats(siteId, { reloadList: true })" in poll         # and once it is done
    refresh = app[app.index("async function refreshDetailStats"):app.index("async function openSiteDetails")]
    assert "/sites/${siteId}" in refresh and "renderDetailStats(currentDetailSite)" in refresh
    opened = app[app.index("async function openSiteDetails"):]
    opened = opened[:opened.index("\n}\n")]
    assert "renderDetailStats(site)" in opened and "startCrawlStatusPolling(site.site_id)" in opened


@pytest.mark.asyncio
@pytest.mark.parametrize("run", ["crawl now", "scheduled"])
async def test_a_crawl_that_finds_no_pages_is_failed_with_a_reason(mock_db, owner, run):
    """Bug: the dashboard showed "Ready" for a site with 0 pages."""
    from app.routes import schedule
    crawler = AsyncMock()
    crawler.crawl.return_value = []
    crawler.get_stats = lambda: {"error_messages": ["403 forbidden"]}
    with patch("app.routes.schedule.CrawlerService", return_value=crawler), \
            patch.object(mock_db, "update_crawl_job", AsyncMock()) as job:
        if run == "scheduled":
            await schedule._execute_crawl_job("https://kababjeesfriedchicken.com", SITE, 5, [], [])
        else:
            await schedule._run_crawl_background("job1", "https://kababjeesfriedchicken.com", SITE, 5, [], [])
    assert job.await_args.kwargs["status"] == "failed"
    assert "blocking crawlers" in job.await_args.kwargs["error"]
    assert (await mock_db.get_site(SITE))["status"] == "failed"
