"""OpenAI-compatible request/response schemas.

The gateway speaks the OpenAI Chat Completions wire format so *any* existing
OpenAI SDK client can point at it by changing only `base_url`. Internally we
normalise every provider's response into `ProviderResult`.
"""

from __future__ import annotations

import time
import uuid
from typing import Any, Literal

from pydantic import BaseModel, Field


class Message(BaseModel):
    role: Literal["system", "user", "assistant", "tool"]
    content: str | None = None
    name: str | None = None


class ChatRequest(BaseModel):
    """Incoming request (OpenAI Chat Completions shape)."""

    model: str
    messages: list[Message]
    max_tokens: int | None = None
    temperature: float | None = None
    stream: bool = False
    # Gateway extensions (all optional, ignored by standard clients)
    user: str | None = None
    metadata: dict[str, Any] = Field(default_factory=dict)


class ProviderResult(BaseModel):
    """Normalised result from any provider."""

    text: str
    model: str
    provider: str
    prompt_tokens: int = 0
    completion_tokens: int = 0
    latency_ms: float = 0.0

    @property
    def total_tokens(self) -> int:
        return self.prompt_tokens + self.completion_tokens


class Choice(BaseModel):
    index: int = 0
    message: Message
    finish_reason: str = "stop"


class Usage(BaseModel):
    prompt_tokens: int = 0
    completion_tokens: int = 0
    total_tokens: int = 0


class GatewayMeta(BaseModel):
    """Gateway-specific telemetry returned alongside the standard payload.

    This is the observability surface: which provider actually served the
    request, whether it was a cache hit, how many fallbacks were tried, and
    what it cost.
    """

    request_id: str
    provider: str
    upstream_model: str
    cached: bool = False
    attempts: list[str] = Field(default_factory=list)
    fallback_used: bool = False
    latency_ms: float = 0.0
    cost_usd: float = 0.0
    team: str | None = None


class ChatResponse(BaseModel):
    """OpenAI-compatible response + a `gateway` block of extra telemetry."""

    id: str = Field(default_factory=lambda: f"chatcmpl-{uuid.uuid4().hex[:24]}")
    object: str = "chat.completion"
    created: int = Field(default_factory=lambda: int(time.time()))
    model: str
    choices: list[Choice]
    usage: Usage
    gateway: GatewayMeta


class ErrorBody(BaseModel):
    message: str
    type: str = "gateway_error"
    code: str | None = None


class ErrorResponse(BaseModel):
    error: ErrorBody
