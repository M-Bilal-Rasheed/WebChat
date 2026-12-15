"""
Regression tests for bugs fixed during the WebChat rebuild.
Each test names the bug it guards against.
"""
from unittest.mock import AsyncMock, MagicMock, patch

import pytest
from langchain_community.vectorstores import FAISS
from langchain_core.documents import Document
from langchain_core.embeddings import DeterministicFakeEmbedding

from app.database.vector_store import VectorStore, chunk_belongs_to_site


# ----------------------------------------------------------------- fixtures

@pytest.fixture
def store(tmp_path):
    """A real FAISS store with deterministic fake embeddings (no model download)."""
    vs = VectorStore()
    vs.embeddings = DeterministicFakeEmbedding(size=32)
    vs.vector_store = FAISS.from_texts(["Initial document"], vs.embeddings, metadatas=[{"source": "init"}])
    vs.index_path = str(tmp_path / "index")
    vs._initialized = True
    return vs


def _doc(text, **meta):
    return Document(page_content=text, metadata=meta)


def _urls(results):
    return {doc.metadata.get("url") for doc, _ in results}


# ------------------------------------------- uploaded documents & site scope

def test_uploaded_documents_are_searched_for_their_site(store):
    """Bug: answers ignored uploaded files because search kept only URLs under the site URL."""
    store.add_documents([
        _doc("Saturday clinic hours", url="https://kestrel.co.uk/hours", site_id="kestrel"),
        _doc("Price list 2026 sports massage", url="doc://kestrel/abc123", site_id="kestrel"),
    ])
    results = store.search_site("price list", k=5, site_id="kestrel", site_url="https://kestrel.co.uk")
    assert "doc://kestrel/abc123" in _urls(results)


def test_search_never_returns_another_sites_chunks(store):
    """Bug: search took the global top-k, then filtered, so one site could see or lose another's content."""
    store.add_documents(
        [_doc(f"other clinic page {i}", url=f"https://other.com/p{i}", site_id="other") for i in range(40)]
        + [_doc("kestrel opening hours", url="https://kestrel.co.uk/hours", site_id="kestrel")]
    )
    results = store.search_site("other clinic page", k=3, site_id="kestrel", site_url="https://kestrel.co.uk")
    assert _urls(results) == {"https://kestrel.co.uk/hours"}


def test_site_url_match_respects_domain_boundary():
    """https://a.com must not match chunks from https://a.com.evil.net."""
    assert chunk_belongs_to_site({"url": "https://a.com/page"}, "s1", "https://a.com")
    assert not chunk_belongs_to_site({"url": "https://a.com.evil.net/page"}, "s1", "https://a.com")
    assert chunk_belongs_to_site({"url": "doc://s1/x"}, "s1", "https://a.com")
    assert not chunk_belongs_to_site({"url": "doc://s2/x"}, "s1", "https://a.com")
    assert not chunk_belongs_to_site({"source": "init"}, "s1", "https://a.com")


def test_deleting_a_site_or_document_removes_its_chunks(store):
    """Bug: FAISS delete was a no-op, so the bot kept answering from deleted content."""
    store.add_documents([
        _doc("kestrel hours", url="https://kestrel.co.uk/hours", site_id="kestrel"),
        _doc("kestrel prices", url="doc://kestrel/d1", site_id="kestrel"),
        _doc("other page", url="https://other.com/a", site_id="other"),
    ])
    assert store.delete_url("doc://kestrel/d1") == 1
    assert store.delete_site("kestrel", "https://kestrel.co.uk") == 1
    remaining = {d.metadata.get("url") for d in store.vector_store.docstore._dict.values()}
    assert remaining == {None, "https://other.com/a"}  # None is the init placeholder


@pytest.mark.asyncio
async def test_recrawling_a_page_replaces_its_chunks(store):
    """Bug: every re-crawl added the same page again, so answers repeated stale text."""
    from app.services.indexer import IndexerService

    db = MagicMock()
    db.save_page = AsyncMock()
    db.update_crawl_job = AsyncMock()
    db.get_site = AsyncMock(return_value={"site_id": "kestrel"})
    page = {"url": "https://kestrel.co.uk/hours", "title": "Hours", "content": "Open Monday to Friday. " * 20}
    with patch("app.services.indexer.get_vector_store", return_value=store), \
         patch("app.services.indexer.get_database", AsyncMock(return_value=db)):
        indexer = IndexerService()
        first = await indexer.index_pages([page], site_id="kestrel")
        count_after_first = store.vector_store.index.ntotal
        await indexer.index_pages([page], site_id="kestrel")
    assert store.vector_store.index.ntotal == count_after_first
    chunk_meta = [d.metadata for d in store.vector_store.docstore._dict.values() if d.metadata.get("url")]
    assert all(m["site_id"] == "kestrel" for m in chunk_meta)
    assert first["indexed_pages"] == 1


# ------------------------------------------------------- behaviour settings

def _engine():
    from app.services.rag_engine import RAGEngine
    with patch("app.services.rag_engine.get_llm_service", return_value=MagicMock()), \
         patch("app.services.rag_engine.get_vector_store", return_value=MagicMock()):
        return RAGEngine()


def test_site_behavior_settings_are_used():
    """Bug: the dashboard's system prompt, temperature and max tokens were saved but never used."""
    engine = _engine()
    prompt = engine._get_system_prompt("Kestrel Physio", "Always answer in a friendly tone.")
    assert "Instructions from the site owner" in prompt and "friendly tone" in prompt
    assert "never invent" in prompt  # grounding rules stay
    assert engine._generation_settings({"temperature": 0.2, "max_tokens": 300}) == (0.2, 300)
    assert "Instructions from the site owner" not in engine._get_system_prompt(None, engine.DEFAULT_BEHAVIOR_PROMPT)


@pytest.mark.asyncio
async def test_streaming_uses_trained_answers():
    """Bug: /api/chat/stream skipped trained Q&A answers that /api/chat used."""
    engine = _engine()
    engine.llm.generate_stream = MagicMock()
    db = MagicMock()
    db.get_site = AsyncMock(return_value={"site_id": "kestrel", "url": "https://kestrel.co.uk", "name": "Kestrel"})
    db.get_conversation_history = AsyncMock(return_value=[])
    db.increment_qa_use_count = AsyncMock()
    db.save_message = AsyncMock()
    engine._check_qa_match = AsyncMock(return_value=({"id": "qa1", "question": "Sunday?", "answer": "Closed on Sundays."}, 0.95))
    engine._retrieve_documents = AsyncMock(return_value=[])
    with patch("app.services.rag_engine.get_database", AsyncMock(return_value=db)):
        chunks = [c async for c in engine.chat_stream("Are you open Sunday?", "s1", site_id="kestrel")]
    *text, answer = chunks
    assert "".join(text) == answer.answer == "Closed on Sundays."
    engine.llm.generate_stream.assert_not_called()
    db.increment_qa_use_count.assert_awaited_once_with("qa1")


# ------------------------------------------------------- scheduled crawling

@pytest.mark.asyncio
async def test_scheduled_crawl_runs_and_records_counts():
    """Bug: scheduled and "crawl now" jobs crashed (wrong crawler argument, index_pages had no site_id)."""
    from app.routes import schedule

    db = MagicMock()
    db.create_scheduled_crawl_job = AsyncMock(return_value="job-1")
    db.update_crawl_job = AsyncMock()
    db.update_site = AsyncMock()
    crawler = MagicMock()
    crawler.crawl = AsyncMock(return_value=[{"url": "https://k.co.uk/", "title": "Home", "content": "x" * 200}])
    indexer = MagicMock()
    indexer.index_pages = AsyncMock(return_value={"indexed_pages": 1, "total_chunks": 2})
    with patch.object(schedule, "get_database", AsyncMock(return_value=db)), \
         patch.object(schedule, "CrawlerService", return_value=crawler), \
         patch.object(schedule, "IndexerService", return_value=indexer):
        await schedule._execute_crawl_job("https://k.co.uk", "kestrel", 5, [], [], trigger="scheduled")

    kwargs = crawler.crawl.call_args.kwargs
    assert kwargs["start_url"] == "https://k.co.uk" and kwargs["job_id"] == "job-1"
    indexer.index_pages.assert_awaited_once()
    assert indexer.index_pages.call_args.kwargs["site_id"] == "kestrel"
    db.update_crawl_job.assert_awaited_with(job_id="job-1", status="completed", pages_crawled=1, pages_indexed=1)
    # Bug: sites stayed "crawling" forever, so "Active sites" on the dashboard was always 0
    db.update_site.assert_awaited_with("kestrel", {"status": "ready"})


# ---------------------------------------------------------------- security

@pytest.mark.asyncio
async def test_analytics_and_admin_routes_require_sign_in(client):
    """Bug: analytics and admin endpoints (including clear-all) were open to anyone."""
    for method, path in [
        ("get", "/api/analytics/overview"),
        ("get", "/api/analytics/conversations"),
        ("get", "/api/analytics/popular-questions"),
        ("get", "/api/analytics/conversations-by-site"),
        ("get", "/api/admin/health"),
        ("get", "/api/admin/stats"),
        ("delete", "/api/admin/clear-all"),
    ]:
        response = await getattr(client, method)(path)
        assert response.status_code in (401, 403), (path, response.status_code)


def test_landing_demo_site_id_is_sanitised():
    """Landing page loads a live widget only for a configured site id, injected safely."""
    from app.public_html import apply_public_html_placeholders

    with patch("app.public_html.settings") as s:
        s.SITE_URL, s.ADMIN_EMAIL = "http://localhost:8000", "a@b.co"
        s.DEMO_SITE_ID = "abc-123'</script><script>alert(1)"
        out = apply_public_html_placeholders("var siteId = '__DEMO_SITE_ID__';")
    assert out == "var siteId = 'abc-123scriptscriptalert1';"


def test_crawler_verifies_https_with_certifi():
    """Bug: crawling failed on Windows with CERTIFICATE_VERIFY_FAILED; the crawler now uses certifi's CA bundle."""
    import inspect
    from app.services import crawler

    source = inspect.getsource(crawler.CrawlerService.crawl)
    assert "certifi.where()" in source and "TCPConnector(ssl=" in source


@pytest.mark.asyncio
async def test_trend_chart_includes_today():
    """Bug: the 7-day chart ended yesterday, so today's chats were missing from the chart but counted below it."""
    from datetime import datetime
    from app.routes import analytics

    today = datetime.utcnow().strftime("%Y-%m-%d")
    db = MagicMock()
    db.conversation_trend = AsyncMock(return_value={
        "daily": {today: (3, 6)}, "current_conversations": 3, "current_messages": 6, "previous_conversations": 0,
    })
    with patch.object(analytics, "get_database", AsyncMock(return_value=db)),          patch.object(analytics, "resolve_site_scope", AsyncMock(return_value=None)):
        trend = await analytics.get_conversation_trend(site_id=None, period="7d", user={"role": "admin"})
    assert len(trend.data) == 7
    assert trend.data[-1].date == today and trend.data[-1].conversations == 3
    assert sum(d.messages for d in trend.data) == trend.total_messages


@pytest.mark.asyncio
async def test_ninety_day_period_is_honoured():
    """Bug: the dashboard's 90D button silently showed 30 days."""
    from app.routes import analytics

    db = MagicMock()
    db.conversation_trend = AsyncMock(return_value={"daily": {}, "current_conversations": 0, "current_messages": 0, "previous_conversations": 0})
    with patch.object(analytics, "get_database", AsyncMock(return_value=db)),          patch.object(analytics, "resolve_site_scope", AsyncMock(return_value=None)):
        trend = await analytics.get_conversation_trend(site_id=None, period="90d", user={"role": "admin"})
    assert len(trend.data) == 90


def test_recrawl_keeps_other_sites_copy_of_the_same_url(store):
    """Bug: re-indexing a URL deleted every site's chunks for it, so one owner's crawl wiped another's."""
    store.add_documents([
        _doc("kestrel blog post", url="https://kestrel.co.uk/blog/a", site_id="kestrel"),
        _doc("kestrel blog post", url="https://kestrel.co.uk/blog/a", site_id="kestrel-blog"),
    ])
    assert store.delete_url("https://kestrel.co.uk/blog/a", site_id="kestrel-blog") == 1
    owners = {d.metadata.get("site_id") for d in store.vector_store.docstore._dict.values() if d.metadata.get("url")}
    assert owners == {"kestrel"}


@pytest.mark.asyncio
async def test_unsaved_site_uses_the_behaviour_the_dashboard_shows():
    """Bug: a new site showed temperature 0.3 / 500 tokens in the dashboard but the bot used the server's 0.7 / 1000."""
    from app.models.schemas import SiteBehaviorConfig, SiteConfig

    engine = _engine()
    db = MagicMock()
    db.get_site = AsyncMock(return_value={"site_id": "kestrel", "url": "https://kestrel.co.uk", "config": {"security": {}}})
    behavior = (await engine._site_context(db, "kestrel"))["behavior"]
    shown = SiteConfig().behavior
    assert engine._generation_settings(behavior) == (shown.temperature, shown.max_tokens)
    assert behavior == SiteBehaviorConfig().model_dump()


@pytest.mark.asyncio
async def test_duplicate_signup_race_returns_conflict_not_500():
    """Bug: two sign-ups with one email at the same moment hit the unique index and returned a 500."""
    from asyncpg.exceptions import UniqueViolationError
    from app.services.auth import AuthService, UserCreate

    db = MagicMock()
    db.get_user_by_email = AsyncMock(return_value=None)
    db.create_user = AsyncMock(side_effect=UniqueViolationError("duplicate key"))
    user = await AuthService(db).create_user(UserCreate(email="sara@kestrel.co.uk", password="Kestrel2026x", name="Sara"))
    assert user is None
