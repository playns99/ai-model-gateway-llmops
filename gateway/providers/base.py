"""Provider adapter interface.

Every upstream (OpenAI, Anthropic, Azure OpenAI, Ollama, …) is normalised
behind this one small interface, which is what lets the router treat them as
interchangeable and fall back between them.
"""

from __future__ import annotations

import time
from abc import ABC, abstractmethod
from typing import Sequence

from ..schemas import Message, ProviderResult


class ProviderError(Exception):
    """An upstream call failed.

    `retryable` tells the router whether falling back to the next target is
    worthwhile (timeouts, 5xx, rate limits) versus pointless (bad request).
    """

    def __init__(self, message: str, *, provider: str, status: int | None = None,
                 retryable: bool = True):
        super().__init__(message)
        self.provider = provider
        self.status = status
        self.retryable = retryable


def estimate_tokens(text: str) -> int:
    """Rough token estimate (~4 chars/token) for providers that don't report usage."""
    return max(1, len(text) // 4)


class Provider(ABC):
    """Base class for all provider adapters."""

    name: str = "base"

    @abstractmethod
    async def chat(
        self,
        messages: Sequence[Message],
        model: str,
        *,
        max_tokens: int | None = None,
        temperature: float | None = None,
        timeout: float = 60.0,
    ) -> ProviderResult:
        """Send a chat completion upstream and return a normalised result."""

    def available(self) -> bool:
        """True when this provider has the credentials/config it needs."""
        return True

    # -- helpers for subclasses -----------------------------------------
    @staticmethod
    def _now() -> float:
        return time.perf_counter()

    @staticmethod
    def _elapsed_ms(started: float) -> float:
        return round((time.perf_counter() - started) * 1000, 2)
