"""OpenAI-compatible provider.

Covers OpenAI itself, **Azure OpenAI**, and any OpenAI-compatible server
(vLLM, TGI, LM Studio, Together, Groq…) — they all speak `/chat/completions`,
so one adapter with a configurable `base_url` handles the lot.
"""

from __future__ import annotations

import os
from typing import Sequence

import httpx

from ..schemas import Message, ProviderResult
from .base import Provider, ProviderError, estimate_tokens


class OpenAIProvider(Provider):
    name = "openai"

    def __init__(self, *, api_key: str | None = None, base_url: str | None = None,
                 name: str | None = None, extra_headers: dict[str, str] | None = None):
        self.api_key = api_key or os.environ.get("OPENAI_API_KEY", "")
        self.base_url = (base_url or os.environ.get("OPENAI_BASE_URL")
                         or "https://api.openai.com/v1").rstrip("/")
        self.extra_headers = extra_headers or {}
        if name:
            self.name = name

    def available(self) -> bool:
        # Local OpenAI-compatible servers (vLLM etc.) often need no key.
        return bool(self.api_key) or "localhost" in self.base_url or "127.0.0.1" in self.base_url

    async def chat(
        self,
        messages: Sequence[Message],
        model: str,
        *,
        max_tokens: int | None = None,
        temperature: float | None = None,
        timeout: float = 60.0,
    ) -> ProviderResult:
        started = self._now()
        payload: dict = {
            "model": model,
            "messages": [
                {"role": m.role, "content": m.content or ""} for m in messages
            ],
        }
        if max_tokens is not None:
            payload["max_tokens"] = max_tokens
        if temperature is not None:
            payload["temperature"] = temperature

        headers = {"Content-Type": "application/json", **self.extra_headers}
        if self.api_key:
            headers["Authorization"] = f"Bearer {self.api_key}"

        try:
            async with httpx.AsyncClient(timeout=timeout) as client:
                resp = await client.post(f"{self.base_url}/chat/completions",
                                         json=payload, headers=headers)
        except httpx.RequestError as exc:
            raise ProviderError(f"network error: {exc}", provider=self.name,
                                retryable=True) from exc

        if resp.status_code >= 400:
            # 4xx (except 408/429) are our fault — falling back won't help.
            retryable = resp.status_code in (408, 409, 429) or resp.status_code >= 500
            raise ProviderError(f"HTTP {resp.status_code}: {resp.text[:300]}",
                                provider=self.name, status=resp.status_code,
                                retryable=retryable)

        data = resp.json()
        text = (data.get("choices") or [{}])[0].get("message", {}).get("content") or ""
        usage = data.get("usage") or {}
        return ProviderResult(
            text=text,
            model=data.get("model", model),
            provider=self.name,
            prompt_tokens=int(usage.get("prompt_tokens") or estimate_tokens(str(payload["messages"]))),
            completion_tokens=int(usage.get("completion_tokens") or estimate_tokens(text)),
            latency_ms=self._elapsed_ms(started),
        )


class AzureOpenAIProvider(OpenAIProvider):
    """Azure OpenAI: different auth header and a deployment-based URL."""

    name = "azure"

    def __init__(self, *, api_key: str | None = None, endpoint: str | None = None,
                 api_version: str | None = None):
        self.api_key = api_key or os.environ.get("AZURE_OPENAI_API_KEY", "")
        self.endpoint = (endpoint or os.environ.get("AZURE_OPENAI_ENDPOINT", "")).rstrip("/")
        self.api_version = api_version or os.environ.get("AZURE_OPENAI_API_VERSION", "2024-10-21")
        self.base_url = self.endpoint
        self.extra_headers = {}

    def available(self) -> bool:
        return bool(self.api_key and self.endpoint)

    async def chat(self, messages, model, *, max_tokens=None, temperature=None, timeout=60.0):
        started = self._now()
        # In Azure, `model` is the *deployment* name.
        url = (f"{self.endpoint}/openai/deployments/{model}/chat/completions"
               f"?api-version={self.api_version}")
        payload: dict = {"messages": [{"role": m.role, "content": m.content or ""} for m in messages]}
        if max_tokens is not None:
            payload["max_tokens"] = max_tokens
        if temperature is not None:
            payload["temperature"] = temperature

        try:
            async with httpx.AsyncClient(timeout=timeout) as client:
                resp = await client.post(url, json=payload, headers={
                    "Content-Type": "application/json", "api-key": self.api_key})
        except httpx.RequestError as exc:
            raise ProviderError(f"network error: {exc}", provider=self.name,
                                retryable=True) from exc

        if resp.status_code >= 400:
            retryable = resp.status_code in (408, 409, 429) or resp.status_code >= 500
            raise ProviderError(f"HTTP {resp.status_code}: {resp.text[:300]}",
                                provider=self.name, status=resp.status_code,
                                retryable=retryable)

        data = resp.json()
        text = (data.get("choices") or [{}])[0].get("message", {}).get("content") or ""
        usage = data.get("usage") or {}
        return ProviderResult(
            text=text, model=model, provider=self.name,
            prompt_tokens=int(usage.get("prompt_tokens") or 0),
            completion_tokens=int(usage.get("completion_tokens") or estimate_tokens(text)),
            latency_ms=self._elapsed_ms(started),
        )
