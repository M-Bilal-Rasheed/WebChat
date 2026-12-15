"""
OpenRouter as the chat model provider (LLM_PROVIDER=openrouter): requests go to OpenRouter's
OpenAI-compatible API with the OpenRouter key, gpt-oss reasoning is sent the way OpenRouter takes it,
and the health check checks the key (OpenRouter lists its models even without one).
"""
import json

import httpx
import pytest

from app.config import settings
from app.services import llm as llm_module
from app.services.llm import OpenAICompatibleService, get_llm_service, reset_llm_service


@pytest.fixture
def calls(monkeypatch):
    """Send the service's HTTP requests to a fake OpenRouter and record them."""
    seen = []

    def handler(request: httpx.Request) -> httpx.Response:
        seen.append(request)
        if request.url.path.endswith("/key"):
            ok = request.headers.get("authorization") == "Bearer or-test-key"
            return httpx.Response(200 if ok else 401, json={"data": {"label": "test"}} if ok else {"error": "bad key"})
        if request.url.path.endswith("/models"):
            return httpx.Response(200, json={"data": [{"id": "openai/gpt-oss-120b"}]})
        return httpx.Response(200, json={"choices": [{"message": {"content": "We open Saturday 09:00 to 13:00."}}]})

    monkeypatch.setattr(llm_module, "_http_client", httpx.AsyncClient(transport=httpx.MockTransport(handler)))
    return seen


@pytest.fixture
def openrouter(monkeypatch):
    monkeypatch.setattr(settings, "LLM_PROVIDER", "openrouter")
    monkeypatch.setattr(settings, "LLM_MODEL", "openai/gpt-oss-120b")
    monkeypatch.setattr(settings, "OPENROUTER_API_KEY", "or-test-key")
    monkeypatch.setattr(settings, "SITE_URL", "https://webchat.vercel.app")
    reset_llm_service()
    yield get_llm_service()
    reset_llm_service()


@pytest.mark.asyncio
async def test_answers_come_from_openrouter_with_the_openrouter_key(openrouter, calls):
    answer = await openrouter.generate("When do you open on Saturday?", system_prompt="Answer from the pages.")
    assert answer == "We open Saturday 09:00 to 13:00."

    req = calls[-1]
    assert str(req.url) == "https://openrouter.ai/api/v1/chat/completions"
    assert req.headers["authorization"] == "Bearer or-test-key"
    assert req.headers["x-title"] == "WebChat"
    assert req.headers["http-referer"] == "https://webchat.vercel.app"
    body = json.loads(req.content)
    assert body["model"] == "openai/gpt-oss-120b"
    # OpenRouter takes reasoning as an object; the Groq-style field must not be sent
    assert body["reasoning"] == {"effort": "low", "exclude": True}
    assert "reasoning_effort" not in body


@pytest.mark.asyncio
async def test_the_health_check_fails_with_a_wrong_key(openrouter, calls, monkeypatch):
    assert await openrouter.check_health() is True
    assert calls[-1].url.path == "/api/v1/key"

    monkeypatch.setattr(openrouter, "api_key", "wrong-key")
    assert await openrouter.check_health() is False


@pytest.mark.asyncio
async def test_a_missing_key_names_the_openrouter_setting(monkeypatch):
    monkeypatch.setattr(settings, "LLM_PROVIDER", "openrouter")
    monkeypatch.setattr(settings, "OPENROUTER_API_KEY", None)
    reset_llm_service()
    try:
        with pytest.raises(RuntimeError, match="OPENROUTER_API_KEY"):
            await get_llm_service().generate("Hi")
    finally:
        reset_llm_service()


@pytest.mark.asyncio
async def test_groq_still_gets_its_own_reasoning_field(calls):
    groq = OpenAICompatibleService("groq", "https://api.groq.com/openai/v1", "gsk-test", "openai/gpt-oss-120b")
    await groq.generate("Hi")
    body = json.loads(calls[-1].content)
    assert str(calls[-1].url) == "https://api.groq.com/openai/v1/chat/completions"
    assert body["reasoning_effort"] == "low" and "reasoning" not in body
    assert "x-title" not in calls[-1].headers
