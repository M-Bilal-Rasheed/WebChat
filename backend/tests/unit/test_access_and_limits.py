"""
Regression tests for the December 2026 end-to-end test: who may read and change what, what counts
against the daily AI limit, what a deleted site leaves behind, and how settings are saved.
"""
import asyncio
import json
from unittest.mock import AsyncMock, MagicMock, patch

import pytest
from jose import jwt

from app.config import settings
from app.core import widget_origin
from app.services.rag_engine import RAGEngine

SITE = "kestrel01"
PASSWORD = "Kestrel#Owner2026"


@pytest.fixture(autouse=True)
def fresh_limits():
    from app.routes.auth import limiter as auth_limiter
    from app.routes.chat import limiter as chat_limiter
    from app.routes.handoff import limiter as handoff_limiter
    for limiter in (auth_limiter, chat_limiter, handoff_limiter):
        limiter.reset()
    widget_origin._cache.clear()


@pytest.fixture
async def people(client, mock_db, monkeypatch):
    """Sara owns the site, Omar is another owner, Amira is Sara's agent."""
    async def this_db():
        return mock_db
    for module in ("schedule", "qa", "documents"):
        monkeypatch.setattr(f"app.routes.{module}.get_database", this_db)
    monkeypatch.setattr("app.routes.qa.get_rag_engine", MagicMock())
    monkeypatch.setattr(mock_db, "get_running_crawl_job", AsyncMock(return_value=None), raising=False)

    async def signup(name):
        res = await client.post("/api/auth/signup", json={"name": name, "email": f"{name}@example.com", "password": PASSWORD})
        body = res.json()
        return {"Authorization": f"Bearer {body['access_token']}"}, body["user"]["id"], body["access_token"]

    sara, sara_id, token = await signup("sara")
    omar, _, _ = await signup("omar")
    await mock_db.create_site({"site_id": SITE, "url": "https://kestrel.example", "name": "Kestrel", "user_id": sara_id, "config": {}})
    res = await client.post("/api/auth/agents", headers=sara, json={
        "name": "Amira", "email": "amira@example.com", "password": PASSWORD, "assigned_site_ids": [SITE]})
    assert res.status_code < 300, res.text
    res = await client.post("/api/auth/login", json={"email": "amira@example.com", "password": PASSWORD})
    amira = {"Authorization": f"Bearer {res.json()['access_token']}"}
    return {"sara": sara, "omar": omar, "amira": amira, "token": token}


# ------------------------------------------------------------------ who may do what

@pytest.mark.asyncio
@pytest.mark.parametrize("method,path", [
    ("GET", "/api/chat/sessions"), ("GET", "/api/chat/history/s1"), ("DELETE", "/api/chat/history/s1"),
    ("GET", "/api/crawl/pages"), ("GET", "/api/crawl/latest"), ("GET", "/api/crawl/status/j1"),
    ("POST", "/api/crawl"), ("POST", "/api/crawl/reindex"), ("DELETE", "/api/crawl/pages/https://kestrel.example/a"),
])
async def test_visitor_chats_and_the_page_index_are_for_admins_only(client, mock_db, people, method, path):
    """Bug: anyone could list, read and delete visitor chats and pages without signing in."""
    body = {"json": {"url": "https://kestrel.example"}} if path == "/api/crawl" else {}
    assert (await client.request(method, path, **body)).status_code == 401
    assert (await client.request(method, path, headers=people["omar"], **body)).status_code == 403


@pytest.mark.asyncio
@pytest.mark.parametrize("method,path,body", [
    ("GET", "qa", None), ("POST", "qa", {"question": "Phone number?", "answer": "Wrong number"}),
    ("GET", "qa/stats", None), ("PUT", "qa/q1", {"answer": "x"}), ("DELETE", "qa/q1", None), ("POST", "qa/q1/toggle", None),
    ("POST", "qa/from-conversation", {"session_id": "s1", "message_index": 1}),
    ("GET", "crawl-schedule", None), ("PUT", "crawl-schedule", {"max_pages": 777}), ("POST", "crawl-now", {}),
    ("GET", "crawl-history", None), ("GET", "crawl-status", None),
])
async def test_only_the_owner_trains_and_crawls_a_site(client, people, method, path, body):
    """Bug: any signed-in user could change another owner's trained answers and crawls."""
    url = f"/api/sites/{SITE}/{path}"
    extra = {"json": body} if body is not None else {}
    assert (await client.request(method, url, **extra)).status_code == 401
    for person in ("omar", "amira"):
        assert (await client.request(method, url, headers=people[person], **extra)).status_code == 403, person


@pytest.mark.asyncio
async def test_agents_cannot_read_analytics(client, people):
    for path in ("overview", "conversations", "popular-questions", "sources-used", "recent-conversations", "conversations-by-site"):
        assert (await client.get(f"/api/analytics/{path}", headers=people["amira"])).status_code == 403, path


@pytest.mark.asyncio
async def test_a_session_lasts_as_long_as_the_setting(people):
    """Bug: JWT_EXPIRE_HOURS (24) was ignored and sessions lasted 7 days."""
    import time
    hours = (jwt.get_unverified_claims(people["token"])["exp"] - time.time()) / 3600
    assert settings.JWT_EXPIRE_HOURS - 0.1 < hours <= settings.JWT_EXPIRE_HOURS


# ------------------------------------------------------------------ settings

@pytest.mark.asyncio
async def test_saving_one_section_keeps_the_others(client, people):
    """Bug: saving Appearance put the Behavior settings back to their defaults."""
    url = f"/api/sites/{SITE}/config"
    behavior = {"system_prompt": "Sign as Team Kestrel.", "temperature": 0, "max_tokens": 200, "show_sources": False}
    assert (await client.put(url, headers=people["sara"], json={"behavior": behavior})).status_code == 200
    saved = (await client.put(url, headers=people["sara"], json={"appearance": {"chat_title": "Kestrel"}})).json()
    assert saved["behavior"] == behavior
    # a field that is left out keeps its value too
    saved = (await client.put(url, headers=people["sara"], json={"behavior": {"max_tokens": 300}})).json()
    assert saved["behavior"] == {**behavior, "max_tokens": 300}
    # "Reset to Default" in Appearance touches nothing else
    reset = (await client.post(f"{url}/reset?section=appearance", headers=people["sara"])).json()
    assert reset["appearance"]["chat_title"] == "Chat with us"
    assert reset["behavior"]["system_prompt"] == "Sign as Team Kestrel."


@pytest.mark.asyncio
async def test_a_wrong_custom_schedule_is_refused(client, people):
    """Bug: "banana" was saved and the crawl never ran."""
    url = f"/api/sites/{SITE}/crawl-schedule"
    for cron in ("banana", "99 2 * * 1", ""):
        res = await client.put(url, headers=people["sara"], json={"enabled": True, "frequency": "custom", "custom_cron": cron})
        assert res.status_code == 400, cron


@pytest.mark.parametrize("cron,weekday", [
    ("0 2 * * 0", "Sunday"), ("0 2 * * 1", "Monday"), ("0 2 * * 7", "Sunday"), ("0 2 * * 5-6", "Friday"), ("0 2 * * thu", "Thursday"),
])
def test_custom_schedule_runs_on_the_standard_cron_day(cron, weekday):
    """Bug: weekday 1 ran on Tuesday, because the scheduler library counts days from Monday."""
    from datetime import datetime, timezone
    from app.services.scheduler import cron_trigger, valid_cron
    wednesday = datetime(2026, 12, 16, 12, tzinfo=timezone.utc)
    run = cron_trigger(cron).get_next_fire_time(None, wednesday)
    assert run.strftime("%A %H:%M %Z") == f"{weekday} 02:00 UTC"
    assert valid_cron("0 2 * * *") and valid_cron("0 2 * * */2") and valid_cron("0 2 * * mon-fri")
    assert not valid_cron("0 2 * * 8") and not valid_cron("0 2 * *")


@pytest.mark.asyncio
@pytest.mark.parametrize("pages,status", [(0, 422), (1, 200), (1000, 200), (1001, 422)])
async def test_page_limit_is_1_to_1000(client, people, pages, status):
    with patch("app.routes.embed.start_crawl", new=AsyncMock()):
        res = await client.post("/api/embed/setup", headers=people["sara"], json={"url": "https://shop.example", "max_pages": pages})
    assert res.status_code == status


@pytest.mark.asyncio
async def test_site_address_is_saved_without_tracking_parameters(client, mock_db, people):
    with patch("app.routes.embed.start_crawl", new=AsyncMock()):
        res = await client.post("/api/embed/setup", headers=people["sara"], json={"url": "https://shop.example/pk?srsltid=AfmB&utm_source=x&lang=en"})
    assert (await mock_db.get_site(res.json()["site_id"]))["url"] == "https://shop.example/pk?lang=en"


@pytest.mark.asyncio
async def test_a_chatbot_from_documents_only(client, mock_db, people):
    """Bug: "Upload documents" always failed, because its docs:// address was refused."""
    with patch("app.routes.embed.start_crawl", new=AsyncMock()) as crawl:
        res = await client.post("/api/embed/setup", headers=people["sara"], json={"url": "docs://kestrel1a2b3c", "name": "Handbook"})
    assert res.status_code == 200, res.text
    assert "chatbot.js" in res.json()["embed_script"]
    crawl.assert_not_awaited()
    site_id = res.json()["site_id"]
    assert (await mock_db.get_site(site_id))["status"] == "ready"
    assert (await client.post(f"/api/sites/{site_id}/crawl-now", headers=people["sara"])).status_code == 400
    assert (await client.post("/api/embed/setup", headers=people["sara"], json={"url": "ftp://x.example"})).status_code == 422


@pytest.mark.asyncio
async def test_offline_form_needs_a_real_email(client, people):
    send = lambda email: client.post("/api/handoff", json={"session_id": "v-" + email, "site_id": SITE, "visitor_email": email})
    assert (await send("not-an-email")).status_code == 422
    assert (await send("visitor@example.com")).status_code == 200


# ------------------------------------------------------------------ chat and the daily limit

@pytest.fixture
def engine(mock_db):
    """The real engine, with a fake AI and no pages."""
    async def this_db():
        return mock_db

    async def pieces(*_, **__):
        for piece in ("Open ", "at\nnine."):
            yield piece
    with patch("app.services.rag_engine.get_llm_service", return_value=MagicMock()), \
         patch("app.services.rag_engine.get_vector_store", return_value=MagicMock()), \
         patch("app.services.rag_engine.get_database", this_db):
        eng = RAGEngine()
        eng.llm.generate = AsyncMock(return_value="Open at nine.")
        eng.llm.generate_stream = MagicMock(side_effect=pieces)
        eng._retrieve_documents = AsyncMock(return_value=[])
        eng._check_qa_match = AsyncMock(return_value=None)
        with patch("app.routes.chat.get_rag_engine", return_value=eng):
            yield eng


def _ask(client, path="/api/chat", message="When do you open?", site_id=SITE):
    return client.post(path, json={"message": message, "session_id": "s1", "site_id": site_id})


def _events(res):
    return [json.loads(line[6:]) for line in res.text.split("\n\n") if line]


@pytest.mark.asyncio
@pytest.mark.parametrize("path", ["/api/chat", "/api/chat/stream"])
async def test_trained_answers_work_after_the_daily_limit(client, people, engine, monkeypatch, path):
    """Bug: trained answers, which never use the AI, counted against the limit and stopped with it."""
    monkeypatch.setattr(settings, "AI_DAILY_LIMIT", 1)
    engine._check_qa_match.return_value = ({"id": "q1", "question": "Sunday?", "answer": "Closed on Sundays."}, 0.95)
    with patch.object(type(await _db()), "increment_qa_use_count", AsyncMock(), create=True):
        for _ in range(3):
            res = await _ask(client, path)
            assert res.status_code == 200 and "Closed on Sundays." in res.text
    engine._check_qa_match.return_value = None
    assert (await _ask(client, path)).status_code == 200         # the one AI answer of the day is still there
    assert (await _ask(client, path)).status_code == 429


async def _db():
    from app.providers.database import MockDatabaseProvider
    return MockDatabaseProvider()


@pytest.mark.asyncio
@pytest.mark.parametrize("path", ["/api/chat", "/api/chat/stream"])
async def test_empty_questions_and_unknown_sites_never_reach_the_ai(client, people, engine, path):
    assert (await _ask(client, path, message="   ")).status_code == 422
    assert (await _ask(client, path, site_id="nosuchsite")).status_code == 404
    assert (await _ask(client, path, site_id=None)).status_code == 404
    engine.llm.generate.assert_not_called()
    engine.llm.generate_stream.assert_not_called()


@pytest.mark.asyncio
async def test_the_answer_arrives_in_pieces_and_ends_with_the_whole_answer(client, people, engine):
    res = await _ask(client, "/api/chat/stream")
    assert res.headers["content-type"].startswith("text/event-stream")
    assert res.headers["x-accel-buffering"] == "no"
    first, second, last = _events(res)
    assert (first, second) == ({"delta": "Open "}, {"delta": "at\nnine."})
    assert last["done"]["answer"] == "Open at\nnine."
    assert last["done"]["sources"] == [] and "suggest_handoff" in last["done"]


@pytest.mark.asyncio
async def test_a_slow_or_broken_ai_gives_a_plain_message(client, people, engine, monkeypatch):
    """Bug: the visitor waited minutes, and a failed answer could show the server's own error text."""
    monkeypatch.setattr(settings, "CHAT_TIMEOUT_SECONDS", 0.05)

    async def slow(*_, **__):
        await asyncio.sleep(5)

    async def slow_pieces(*_, **__):
        await asyncio.sleep(5)
        yield "late"
    engine.llm.generate, engine.llm.generate_stream = slow, slow_pieces
    assert (await _ask(client)).status_code == 504
    assert (await _ask(client, "/api/chat/stream")).status_code == 504

    async def breaks(*_, **__):
        yield "Open "
        raise RuntimeError("secret-host refused the key")
    engine.llm.generate = AsyncMock(side_effect=RuntimeError("secret-host refused the key"))
    engine.llm.generate_stream = breaks
    plain, streamed = await _ask(client), await _ask(client, "/api/chat/stream")
    assert plain.status_code == 500 and "secret-host" not in plain.text
    assert "error" in _events(streamed)[-1] and "secret-host" not in streamed.text


# ------------------------------------------------------------------ deleting a site

@pytest.mark.asyncio
async def test_a_deleted_site_leaves_nothing_behind(client, mock_db, people, engine):
    """Bug: the chat went on answering with trained answers, and the pages stayed listed."""
    await mock_db.save_page("https://kestrel.example/hours", "Hours", "Open", site_id=SITE)
    await mock_db.save_page("https://other.example/", "Other", "Open", site_id="other")
    engine._qa_cache[SITE] = [{"id": "q1", "question": "Sunday?", "answer": "Closed"}]
    scheduler = MagicMock()
    with patch("app.routes.sites.get_rag_engine", return_value=engine), \
         patch("app.routes.sites.get_scheduler", return_value=scheduler), \
         patch("app.routes.sites.get_vector_store", return_value=MagicMock()) as store:
        assert (await client.delete(f"/api/sites/{SITE}", headers=people["sara"])).status_code == 200
    store.return_value.delete_site.assert_called_once_with(SITE, "https://kestrel.example")
    scheduler.remove_crawl_schedule.assert_called_once_with(SITE)
    assert SITE not in engine._qa_cache
    assert [p["url"] for p in await mock_db.get_all_pages()] == ["https://other.example/"]
    assert (await _ask(client)).status_code == 404


@pytest.mark.parametrize("frequency,expected", [
    ("daily", "Thursday 17 02:00 UTC"), ("weekly", "Sunday 20 02:00 UTC"), ("monthly", "Friday 01 02:00 UTC"),
])
def test_schedules_run_when_the_dashboard_says(frequency, expected):
    """Bug: Weekly says "Sundays at 2:00 AM UTC" but ran on Mondays, in the server's own time zone."""
    from datetime import datetime, timezone
    from app.services.scheduler import get_scheduler
    wednesday = datetime(2026, 12, 16, 12, tzinfo=timezone.utc)
    run = get_scheduler()._get_trigger(frequency).get_next_fire_time(None, wednesday)
    assert run.strftime("%A %d %H:%M %Z") == expected
