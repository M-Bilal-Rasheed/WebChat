"""
Provider-agnostic chat LLM service.

Groq (default), OpenRouter and OpenAI share the OpenAI-compatible Chat Completions
API, so all three go through one HTTP client here. Ollama stays available for fully local
setups and is delegated to OllamaService.
"""
import json
from typing import AsyncGenerator, Dict, List, Optional

import httpx
from loguru import logger

from app.config import settings

_http_client: Optional[httpx.AsyncClient] = None


def _get_http_client() -> httpx.AsyncClient:
    global _http_client
    if _http_client is None or _http_client.is_closed:
        _http_client = httpx.AsyncClient(
            timeout=httpx.Timeout(45.0, connect=10.0),
            limits=httpx.Limits(max_connections=32, max_keepalive_connections=16),
        )
    return _http_client


def _model_options(model: str, provider: str = "groq") -> Dict:
    """Extra request fields per model family.

    gpt-oss models reason before answering; "low" keeps that short so the reply
    fits in LLM_MAX_TOKENS and arrives quickly. OpenRouter takes this as a
    `reasoning` object; Groq and OpenAI take `reasoning_effort`.
    """
    if "gpt-oss" not in (model or ""):
        return {}
    if provider == "openrouter":
        return {"reasoning": {"effort": "low", "exclude": True}}
    return {"reasoning_effort": "low"}


def _messages(prompt: str, system_prompt: Optional[str]) -> List[Dict[str, str]]:
    msgs: List[Dict[str, str]] = []
    if system_prompt:
        msgs.append({"role": "system", "content": system_prompt})
    msgs.append({"role": "user", "content": prompt})
    return msgs


class OpenAICompatibleService:
    """Chat completions against an OpenAI-compatible endpoint (Groq, OpenRouter, OpenAI)."""

    def __init__(self, provider: str, base_url: str, api_key: Optional[str], model: str):
        self.provider = provider
        self.base_url = base_url.rstrip("/")
        self.api_key = api_key
        self.model = model

    def _headers(self) -> Dict[str, str]:
        if not self.api_key:
            raise RuntimeError(
                f"{self.provider.upper()}_API_KEY is not set. Add it to backend/.env."
            )
        headers = {"Authorization": f"Bearer {self.api_key}", "Content-Type": "application/json"}
        if self.provider == "openrouter":
            # Optional attribution headers OpenRouter shows on its dashboard
            headers["X-Title"] = settings.APP_NAME or "WebChat"
            if settings.SITE_URL:
                headers["HTTP-Referer"] = settings.SITE_URL
        return headers

    def _error(self, response: httpx.Response) -> str:
        body = (response.text or "").strip()[:500]
        hint = ""
        if response.status_code == 404 and "model" in body.lower():
            hint = f" Set LLM_MODEL in backend/.env to a model your {self.provider} account can use."
        return f"{self.provider} returned status {response.status_code}: {body or '(empty)'}{hint}"

    async def generate(
        self,
        prompt: str,
        system_prompt: str = None,
        temperature: float = 0.7,
        max_tokens: int = 2000,
    ) -> str:
        client = _get_http_client()
        try:
            response = await client.post(
                f"{self.base_url}/chat/completions",
                headers=self._headers(),
                json={
                    "model": self.model,
                    "messages": _messages(prompt, system_prompt),
                    "temperature": temperature,
                    "max_tokens": max_tokens,
                    "stream": False,
                    **_model_options(self.model, self.provider),
                },
            )
        except httpx.TimeoutException:
            raise Exception("LLM request timed out. Please try again.")
        if response.status_code != 200:
            detail = self._error(response)
            logger.error(detail)
            raise Exception(detail)
        data = response.json()
        return (data.get("choices") or [{}])[0].get("message", {}).get("content", "") or ""

    async def generate_stream(
        self,
        prompt: str,
        system_prompt: str = None,
        temperature: float = 0.7,
        max_tokens: int = 2000,
    ) -> AsyncGenerator[str, None]:
        client = _get_http_client()
        async with client.stream(
            "POST",
            f"{self.base_url}/chat/completions",
            headers=self._headers(),
            json={
                "model": self.model,
                "messages": _messages(prompt, system_prompt),
                "temperature": temperature,
                "max_tokens": max_tokens,
                "stream": True,
                **_model_options(self.model, self.provider),
            },
        ) as response:
            if response.status_code != 200:
                await response.aread()
                detail = self._error(response)
                logger.error(detail)
                raise Exception(detail)
            async for line in response.aiter_lines():
                if not line or not line.startswith("data:"):
                    continue
                payload = line[5:].strip()
                if payload == "[DONE]":
                    break
                try:
                    chunk = json.loads(payload)
                except json.JSONDecodeError:
                    continue
                delta = (chunk.get("choices") or [{}])[0].get("delta", {}).get("content")
                if delta:
                    yield delta

    async def check_health(self) -> bool:
        if self.provider == "openrouter":
            # OpenRouter lists its models without a key, so check the key itself
            try:
                response = await _get_http_client().get(
                    f"{self.base_url}/key", headers=self._headers(), timeout=10.0
                )
                return response.status_code == 200
            except Exception as e:
                logger.warning(f"openrouter key check failed: {e}")
                return False
        return bool(await self.list_models())

    async def list_models(self) -> list:
        try:
            response = await _get_http_client().get(
                f"{self.base_url}/models", headers=self._headers(), timeout=10.0
            )
            if response.status_code == 200:
                return [m.get("id") for m in response.json().get("data", [])]
        except Exception as e:
            logger.warning(f"{self.provider} model listing failed: {e}")
        return []


_llm_service = None


def get_llm_service():
    """Return the chat LLM service for the configured LLM_PROVIDER."""
    global _llm_service
    if _llm_service is not None:
        return _llm_service

    provider = settings.LLM_PROVIDER
    if provider == "groq":
        _llm_service = OpenAICompatibleService(
            "groq", settings.GROQ_BASE_URL, settings.GROQ_API_KEY, settings.LLM_MODEL
        )
    elif provider == "openrouter":
        _llm_service = OpenAICompatibleService(
            "openrouter", settings.OPENROUTER_BASE_URL, settings.OPENROUTER_API_KEY, settings.LLM_MODEL
        )
    elif provider == "openai":
        _llm_service = OpenAICompatibleService(
            "openai", settings.OPENAI_BASE_URL, settings.OPENAI_API_KEY, settings.LLM_MODEL
        )
    elif provider == "ollama":
        from app.services.ollama import get_ollama_service
        _llm_service = get_ollama_service()
    else:
        raise ValueError(
            f"LLM_PROVIDER '{provider}' is not supported for chat. Use groq, openrouter, openai or ollama."
        )
    logger.info(f"Chat LLM: {provider} ({settings.LLM_MODEL})")
    return _llm_service


def reset_llm_service():
    """Drop the cached service (tests or config changes)."""
    global _llm_service
    _llm_service = None
