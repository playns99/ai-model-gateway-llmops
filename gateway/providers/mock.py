"""Mock provider — makes the whole gateway runnable and testable with no API keys.

This is what lets `make demo` and the test suite prove routing, fallback,
caching, budgets and metrics end-to-end offline. Behaviour is driven by the
model name so scenarios are easy to script:

    mock-good            → always succeeds
    mock-fail            → always fails (retryable) — use to demo fallback
    mock-slow            → succeeds after ~400ms — use to demo latency/timeouts
    mock-badrequest      → fails non-retryably (router must NOT fall back)
"""

from __future__ import annotations

import asyncio
from typing import Sequence

from ..schemas import Message, ProviderResult
from .base import Provider, ProviderError, estimate_tokens


class MockProvider(Provider):
    name = "mock"

    def __init__(self, *, latency_ms: float = 5.0):
        self.latency_ms = latency_ms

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

        if model == "mock-fail":
            raise ProviderError("simulated upstream outage", provider=self.name,
                                status=503, retryable=True)
        if model == "mock-badrequest":
            raise ProviderError("simulated invalid request", provider=self.name,
                                status=400, retryable=False)

        delay = 0.4 if model == "mock-slow" else self.latency_ms / 1000
        await asyncio.sleep(delay)

        prompt = "\n".join(m.content or "" for m in messages)
        last_user = next((m.content or "" for m in reversed(messages) if m.role == "user"), "")
        text = f"[{model}] {last_user.strip()[:280]}"

        return ProviderResult(
            text=text,
            model=model,
            provider=self.name,
            prompt_tokens=estimate_tokens(prompt),
            completion_tokens=estimate_tokens(text),
            latency_ms=self._elapsed_ms(started),
        )
