"""Anthropic (Claude) provider — Messages API."""

from __future__ import annotations

import os
from typing import Sequence

import httpx

from ..schemas import Message, ProviderResult
from .base import Provider, ProviderError, estimate_tokens

ANTHROPIC_VERSION = "2023-06-01"


class AnthropicProvider(Provider):
    name = "anthropic"

    def __init__(self, *, api_key: str | None = None, base_url: str | None = None):
        self.api_key = api_key or os.environ.get("ANTHROPIC_API_KEY", "")
        self.base_url = (base_url or os.environ.get("ANTHROPIC_BASE_URL")
                         or "https://api.anthropic.com/v1").rstrip("/")

    def available(self) -> bool:
        return bool(self.api_key)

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

        # Anthropic takes the system prompt as a top-level field, not a message.
        system_parts = [m.content for m in messages if m.role == "system" and m.content]
        convo = [
            {"role": ("assistant" if m.role == "assistant" else "user"),
             "content": m.content or ""}
            for m in messages if m.role in ("user", "assistant")
        ]
        if not convo:
            convo = [{"role": "user", "content": ""}]

        payload: dict = {
            "model": model,
            "messages": convo,
            "max_tokens": max_tokens or 1024,   # required by the Messages API
        }
        if system_parts:
            payload["system"] = "\n\n".join(system_parts)
        if temperature is not None:
            payload["temperature"] = temperature

        try:
            async with httpx.AsyncClient(timeout=timeout) as client:
                resp = await client.post(
                    f"{self.base_url}/messages",
                    json=payload,
                    headers={
                        "Content-Type": "application/json",
                        "x-api-key": self.api_key,
                        "anthropic-version": ANTHROPIC_VERSION,
                    },
                )
        except httpx.RequestError as exc:
            raise ProviderError(f"network error: {exc}", provider=self.name,
                                retryable=True) from exc

        if resp.status_code >= 400:
            retryable = resp.status_code in (408, 409, 429) or resp.status_code >= 500
            raise ProviderError(f"HTTP {resp.status_code}: {resp.text[:300]}",
                                provider=self.name, status=resp.status_code,
                                retryable=retryable)

        data = resp.json()
        text = "".join(
            block.get("text", "")
            for block in (data.get("content") or [])
            if block.get("type") == "text"
        )
        usage = data.get("usage") or {}
        return ProviderResult(
            text=text,
            model=data.get("model", model),
            provider=self.name,
            prompt_tokens=int(usage.get("input_tokens") or 0),
            completion_tokens=int(usage.get("output_tokens") or estimate_tokens(text)),
            latency_ms=self._elapsed_ms(started),
        )
