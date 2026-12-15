"""
Unit tests for the Groq / OpenAI-compatible chat service (app/services/llm.py).
HTTP is served by httpx.MockTransport, so no network or API key is needed.
"""
import json

import httpx
import pytest

from app.services import llm


def _client(handler):
    return httpx.AsyncClient(transport=httpx.MockTransport(handler))


@pytest.fixture
def service(monkeypatch):
    def use(handler):
        monkeypatch.setattr(llm, "_get_http_client", lambda: _client(handler))
        return llm.OpenAICompatibleService("groq", "https://api.groq.com/openai/v1", "test-key", "llama-3.3-70b-versatile")
    return use


@pytest.mark.asyncio
async def test_generate_sends_system_prompt_and_returns_text(service):
    seen = {}

    def handler(request: httpx.Request):
        seen["url"] = str(request.url)
        seen["auth"] = request.headers["Authorization"]
        seen["body"] = json.loads(request.content)
        return httpx.Response(200, json={"choices": [{"message": {"content": "Open 9 to 5"}}]})

    text = await service(handler).generate("When are you open?", "Be brief", temperature=0, max_tokens=50)

    assert text == "Open 9 to 5"
    assert seen["url"] == "https://api.groq.com/openai/v1/chat/completions"
    assert seen["auth"] == "Bearer test-key"
    assert seen["body"]["model"] == "llama-3.3-70b-versatile"
    assert seen["body"]["temperature"] == 0
    assert seen["body"]["messages"][0] == {"role": "system", "content": "Be brief"}


@pytest.mark.asyncio
async def test_stream_yields_deltas_until_done(service):
    events = [
        {"choices": [{"delta": {"role": "assistant"}}]},
        {"choices": [{"delta": {"content": "Hello"}}]},
        {"choices": [{"delta": {"content": " there"}}]},
    ]
    body = "".join(f"data: {json.dumps(e)}\n\n" for e in events) + "data: [DONE]\n\n"

    def handler(request):
        return httpx.Response(200, text=body, headers={"content-type": "text/event-stream"})

    chunks = [c async for c in service(handler).generate_stream("Hi")]
    assert "".join(chunks) == "Hello there"


@pytest.mark.asyncio
async def test_api_error_is_reported_with_status(service):
    def handler(request):
        return httpx.Response(401, json={"error": {"message": "Invalid API Key"}})

    with pytest.raises(Exception) as err:
        await service(handler).generate("Hi")
    assert "401" in str(err.value)


@pytest.mark.asyncio
async def test_missing_key_gives_clear_message(monkeypatch):
    svc = llm.OpenAICompatibleService("groq", "https://api.groq.com/openai/v1", None, "m")
    monkeypatch.setattr(llm, "_get_http_client", lambda: _client(lambda r: httpx.Response(200)))
    with pytest.raises(RuntimeError, match="GROQ_API_KEY"):
        await svc.generate("Hi")


def test_provider_selection_follows_settings(monkeypatch):
    llm.reset_llm_service()
    monkeypatch.setattr(llm.settings, "LLM_PROVIDER", "groq")
    monkeypatch.setattr(llm.settings, "GROQ_API_KEY", "k")
    try:
        svc = llm.get_llm_service()
        assert isinstance(svc, llm.OpenAICompatibleService) and svc.provider == "groq"
    finally:
        llm.reset_llm_service()


@pytest.mark.asyncio
async def test_reasoning_models_get_low_effort(service):
    """gpt-oss models reason first; low effort keeps the answer inside the token limit."""
    seen = {}

    def handler(request):
        seen.update(json.loads(request.content))
        return httpx.Response(200, json={"choices": [{"message": {"content": "ok"}}]})

    svc = service(handler)
    svc.model = "openai/gpt-oss-120b"
    await svc.generate("Hi")
    assert seen["reasoning_effort"] == "low"
    svc.model = "llama-3.1-8b-instant"
    seen.clear()
    await svc.generate("Hi")
    assert "reasoning_effort" not in seen


def test_default_model_is_available_on_groq():
    """llama-3.3-70b-versatile was retired on Groq; the default must be a current model."""
    from app.config import Settings
    assert Settings(_env_file=None).LLM_MODEL == "openai/gpt-oss-120b"
