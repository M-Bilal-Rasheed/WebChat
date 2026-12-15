"""
Daily AI limit for the whole app: AI_DAILY_LIMIT answers per UTC day, all sites and visitors together.
After that the chat is refused with 429 / code "ai_daily_limit" before the AI is called (the widget then
offers "Talk to a person"), and the count starts again the next day.
"""
from datetime import date, datetime, timezone
from unittest.mock import AsyncMock, MagicMock, patch

import pytest

from app.config import settings
from app.models.schemas import ChatResponse

SITE = "kestrel01"


def _ask(client, site_id=SITE, session="s1"):
    return client.post("/api/chat", json={"message": "Do you open on Saturday?", "session_id": session, "site_id": site_id})


@pytest.fixture(autouse=True)
def fresh_minute_limit():
    """The per-minute rate limit is shared by all tests in the run; start each test with it empty."""
    from app.routes.chat import limiter
    limiter.reset()
    yield
    limiter.reset()


@pytest.fixture
def engine():
    """A fake RAG engine, so the test counts AI calls without calling the AI."""
    eng = MagicMock()
    eng.answered = 0

    async def chat(*, before_ai, **_):
        await before_ai()           # the real engine counts here, just before it calls the AI
        eng.answered += 1
        return ChatResponse(answer="Saturday 09:00 to 13:00.", sources=[], session_id="s1", confidence=0.9)

    async def chat_stream(**kwargs):
        yield await chat(**kwargs)

    eng.chat, eng.chat_stream = chat, chat_stream
    with patch("app.routes.chat.get_rag_engine", return_value=eng):
        yield eng


@pytest.fixture
async def two_sites(mock_db):
    for sid in (SITE, "harbour02"):
        await mock_db.create_site({"site_id": sid, "url": f"https://{sid}.example", "name": sid, "config": {}})


@pytest.fixture
def limit_5(monkeypatch):
    monkeypatch.setattr(settings, "AI_DAILY_LIMIT", 5)


@pytest.mark.asyncio
async def test_the_sixth_question_of_the_day_is_refused_and_the_ai_is_not_called(client, two_sites, engine, limit_5):
    # five answers in total, spread over two sites and three visitors: the limit is for the whole app
    asks = [(SITE, "a"), (SITE, "b"), ("harbour02", "c"), (SITE, "a"), ("harbour02", "c")]
    for site_id, session in asks:
        res = await _ask(client, site_id, session)
        assert res.status_code == 200
    assert engine.answered == 5

    res = await _ask(client, "harbour02", "new-visitor")
    assert res.status_code == 429
    detail = res.json()["detail"]
    assert detail["code"] == "ai_daily_limit"
    assert "talk to a person" in detail["message"].lower()
    assert engine.answered == 5  # the refused question never reached the AI


@pytest.mark.asyncio
async def test_the_streaming_chat_counts_against_the_same_limit(client, two_sites, engine, limit_5):
    for i in range(5):
        assert (await _ask(client, session=f"v{i}")).status_code == 200
    res = await client.post("/api/chat/stream", json={"message": "Hi", "session_id": "v9", "site_id": SITE})
    assert res.status_code == 429
    assert res.json()["detail"]["code"] == "ai_daily_limit"


@pytest.mark.asyncio
async def test_the_limit_starts_again_the_next_day(client, two_sites, engine, limit_5):
    today = datetime(2026, 11, 25, 23, 50, tzinfo=timezone.utc)
    tomorrow = datetime(2026, 11, 26, 0, 5, tzinfo=timezone.utc)

    class Clock(datetime):
        now_value = today

        @classmethod
        def now(cls, tz=None):
            return cls.now_value

    with patch("app.core.ai_limit.datetime", Clock):
        for i in range(5):
            assert (await _ask(client, session=f"v{i}")).status_code == 200
        assert (await _ask(client)).status_code == 429
        Clock.now_value = tomorrow
        assert (await _ask(client)).status_code == 200


@pytest.mark.asyncio
async def test_a_limit_of_zero_turns_the_limit_off(client, two_sites, engine, monkeypatch):
    monkeypatch.setattr(settings, "AI_DAILY_LIMIT", 0)
    for i in range(8):
        assert (await _ask(client, session=f"v{i}")).status_code == 200


@pytest.mark.asyncio
async def test_refused_requests_are_not_counted(mock_db):
    day = date(2026, 11, 25)
    assert [await mock_db.take_ai_request("global", day, 2) for _ in range(4)] == [True, True, False, False]
    assert await mock_db.take_ai_request("global", date(2026, 11, 26), 2) is True


def test_the_widget_offers_a_person_when_the_limit_is_reached():
    import pathlib
    src = (pathlib.Path(__file__).resolve().parents[3] / "frontend" / "src" / "widget" / "chatbot.js").read_text(encoding="utf-8")
    assert 'data.detail.code === "ai_daily_limit"' in src
    block = src[src.index("function showDailyLimit"):src.index("function suggestHandoff")]
    assert "Talk to a person" in block and 'startHandoff("ai_daily_limit")' in block
