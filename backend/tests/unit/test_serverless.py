"""Serverless (Vercel) pieces: re-crawl timing, the pgvector site filter and batch keys."""
from datetime import datetime, timedelta, timezone

from app.database.pgvector_store import PgVectorStore, _like
from app.routes.batch_crawl import _due
from app.services.batch_crawl import crawl_key


def test_never_crawled_site_is_due():
    assert _due({"frequency": "daily"}, None)


def test_daily_recrawl_due_after_a_day_not_before():
    now = datetime.now(timezone.utc).replace(tzinfo=None)
    assert _due({"frequency": "daily"}, now - timedelta(days=2))
    assert not _due({"frequency": "monthly"}, now - timedelta(minutes=5))


def test_like_pattern_takes_wildcards_literally():
    assert _like("https://a.com/x_y%") == r"https://a.com/x\_y\%%"


def test_site_filter_matches_tagged_and_untagged_chunks_of_the_site():
    where, params = PgVectorStore._site_filter("s1", "https://shop.com/")
    assert where.startswith("(site_id = %s OR (site_id IS NULL AND")
    assert params[0] == "s1"
    assert "doc://s1/%" in params
    assert "https://shop.com" in params and "https://shop.com/%" in params
    # https://shop.com.evil must not match: only "/", "?" and "#" may follow the base
    assert "https://shop.com%" not in params


def test_crawl_key_is_per_job():
    assert crawl_key("a") != crawl_key("b")
    assert crawl_key("a") == crawl_key("a")


# ------------------------------------------------------------------ starting a crawl

import pytest
from unittest.mock import AsyncMock, patch


@pytest.fixture
def as_admin(app):
    from app.routes.auth import require_admin
    app.dependency_overrides[require_admin] = lambda: {"_id": "a1", "role": "admin"}
    yield
    app.dependency_overrides.clear()


@pytest.mark.asyncio
async def test_crawl_endpoint_runs_the_crawl_in_process_on_a_normal_server(client, as_admin):
    with patch("app.routes.crawl._crawl_and_index", new_callable=AsyncMock) as crawl:
        response = await client.post("/api/crawl", json={"url": "https://shop.example", "max_pages": 5})
    assert response.status_code == 200, response.text
    assert response.json()["status"] == "running"
    crawl.assert_awaited_once()
    assert crawl.await_args.args[1:3] == ("https://shop.example", 5)


@pytest.mark.asyncio
async def test_crawl_endpoint_starts_batches_on_serverless(client, as_admin, monkeypatch):
    from app.config import settings
    monkeypatch.setattr(settings, "SERVERLESS", True)
    with patch("app.services.batch_crawl.launch_batched_crawl", new_callable=AsyncMock) as launch, \
         patch("app.routes.crawl._crawl_and_index", new_callable=AsyncMock) as in_process:
        response = await client.post("/api/crawl", json={"url": "https://shop.example", "max_pages": 5})
    assert response.status_code == 200, response.text
    launch.assert_awaited_once()
    in_process.assert_not_awaited()
