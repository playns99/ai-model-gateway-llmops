"""Ollama provider — self-hosted open models (Llama, Qwen, Mistral…).

Free and local: the cheapest fallback tier, and how you prove the gateway works
end-to-end with a real model and zero API spend.
"""

from __future__ import annotations

import os
from typing import Sequence

import httpx

from ..schemas import Message, ProviderResult
from .base import Provider, ProviderError, estimate_tokens


class OllamaProvider(Provider):
    name = "ollama"

    def __init__(self, *, base_url: str | None = None):
        self.base_url = (base_url or os.environ.get("OLLAMA_BASE_URL")
                         or "http://localhost:11434").rstrip("/")

    def available(self) -> bool:
        return True  # local daemon; failures surface as retryable errors

    async def chat(
        self,
        messages: Sequence[Message],
        model: str,
        *,
        max_tokens: int | None = None,
        temperature: float | None = None,
        timeout: float = 120.0,
    ) -> ProviderResult:
        started = self._now()
        options: dict = {}
        if max_tokens is not None:
            options["num_predict"] = max_tokens
        if temperature is not None:
            options["temperature"] = temperature

        payload = {
            "model": model,
            "messages": [{"role": m.role, "content": m.content or ""} for m in messages],
            "stream": False,
        }
        if options:
            payload["options"] = options

        try:
            async with httpx.AsyncClient(timeout=timeout) as client:
                resp = await client.post(f"{self.base_url}/api/chat", json=payload)
        except httpx.RequestError as exc:
            raise ProviderError(
                f"cannot reach Ollama at {self.base_url} ({exc}) — is `ollama serve` running?",
                provider=self.name, retryable=True) from exc

        if resp.status_code >= 400:
            raise ProviderError(f"HTTP {resp.status_code}: {resp.text[:300]}",
                                provider=self.name, status=resp.status_code,
                                retryable=resp.status_code >= 500)

        data = resp.json()
        text = (data.get("message") or {}).get("content", "")
        return ProviderResult(
            text=text,
            model=data.get("model", model),
            provider=self.name,
            prompt_tokens=int(data.get("prompt_eval_count") or 0),
            completion_tokens=int(data.get("eval_count") or estimate_tokens(text)),
            latency_ms=self._elapsed_ms(started),
        )
