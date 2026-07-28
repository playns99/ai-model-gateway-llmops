"""AI Model Gateway — a production LLM gateway.

Routing + automatic fallback across providers, response caching, per-team cost
governance, rate limiting, and SRE-grade observability behind a single
OpenAI-compatible API.
"""

__version__ = "0.1.0"

from .schemas import ChatRequest, ChatResponse  # noqa: F401

__all__ = ["ChatRequest", "ChatResponse", "__version__"]
