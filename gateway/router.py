"""The router — resolve a virtual model, serve from cache, or dispatch upstream
with automatic fallback, then price, meter and record the result.

This is the core value of the gateway:

    client asks for "smart"
        → cache hit?           → return instantly, $0
        → anthropic/claude…    → try it
        → on retryable failure → openai/gpt-4o
        → on retryable failure → ollama/llama3.2   (free, local)
        → all failed           → structured error

One virtual model name, many providers, zero client changes.
"""

from __future__ import annotations

import time
import uuid
from dataclasses import dataclass

from .cache import ResponseCache, cache_key
from .config import Config, Target
from .observability import (CACHE_HITS, CACHE_MISSES, COST, FALLBACKS, LATENCY,
                            REQUESTS, TOKENS, UPSTREAM_ERRORS, get_logger, log_event)
from .providers import Provider, ProviderError
from .schemas import (ChatRequest, ChatResponse, Choice, GatewayMeta, Message,
                      ProviderResult, Usage)
from .store import UsageRecord, UsageStore

logger = get_logger("gateway.router")


class NoTargetAvailable(Exception):
    """Every target in the chain failed (or none were configured/available)."""

    def __init__(self, message: str, attempts: list[str], errors: list[str]):
        super().__init__(message)
        self.attempts = attempts
        self.errors = errors


@dataclass
class RouteOutcome:
    response: ChatResponse
    result: ProviderResult
    cached: bool


class Router:
    def __init__(self, config: Config, providers: dict[str, Provider],
                 cache: ResponseCache, store: UsageStore):
        self.config = config
        self.providers = providers
        self.cache = cache
        self.store = store

    # ------------------------------------------------------------------
    async def route(self, req: ChatRequest, *, team: str = "default",
                    request_id: str | None = None) -> RouteOutcome:
        request_id = request_id or f"req_{uuid.uuid4().hex[:16]}"
        targets = self.config.targets_for(req.model)
        key = cache_key(req.model, req.messages, req.max_tokens, req.temperature)

        # ---- 1. cache ------------------------------------------------
        lookup_started = time.perf_counter()
        cached = self.cache.get(key)
        if cached is not None:
            CACHE_HITS.inc()
            # Report the *cache serve* time, not the original upstream latency —
            # otherwise metrics would overstate how slow cache hits are.
            served = cached.model_copy(update={
                "latency_ms": round((time.perf_counter() - lookup_started) * 1000, 3)})
            log_event(logger, "cache_hit", request_id=request_id, team=team,
                      model=req.model, provider=served.provider)
            outcome = self._build(req, served, request_id, team,
                                  attempts=[f"cache:{served.provider}/{served.model}"],
                                  cached=True, fallback_used=False, cost_usd=0.0)
            self._record(outcome, team, req.model, status="cache_hit")
            REQUESTS.labels(team, req.model, cached.provider, "cache_hit").inc()
            return outcome
        CACHE_MISSES.inc()

        # ---- 2. dispatch with fallback --------------------------------
        attempts: list[str] = []
        errors: list[str] = []
        for index, target in enumerate(targets):
            provider = self.providers.get(target.provider)
            if provider is None:
                errors.append(f"{target}: unknown provider")
                continue
            if not provider.available():
                errors.append(f"{target}: provider not configured (missing credentials)")
                continue

            attempts.append(str(target))
            try:
                result = await provider.chat(
                    req.messages, target.model,
                    max_tokens=req.max_tokens, temperature=req.temperature)
            except ProviderError as exc:
                UPSTREAM_ERRORS.labels(target.provider, str(exc.retryable).lower()).inc()
                errors.append(f"{target}: {exc}")
                log_event(logger, "upstream_error", request_id=request_id,
                          target=str(target), retryable=exc.retryable, error=str(exc))
                if not exc.retryable:
                    break            # our fault — another provider won't fix it
                continue             # try the next target in the chain

            fallback_used = index > 0
            if fallback_used:
                FALLBACKS.labels(req.model).inc()

            cost = self.config.price_for(target.model).cost_usd(
                result.prompt_tokens, result.completion_tokens)

            self.cache.set(key, result)
            outcome = self._build(req, result, request_id, team, attempts=attempts,
                                  cached=False, fallback_used=fallback_used,
                                  cost_usd=cost)
            self._record(outcome, team, req.model, status="ok")

            REQUESTS.labels(team, req.model, target.provider, "ok").inc()
            LATENCY.labels(req.model, target.provider).observe(result.latency_ms / 1000)
            TOKENS.labels(target.provider, "prompt").inc(result.prompt_tokens)
            TOKENS.labels(target.provider, "completion").inc(result.completion_tokens)
            COST.labels(team, target.provider).inc(cost)
            log_event(logger, "request_served", request_id=request_id, team=team,
                      model=req.model, target=str(target), fallback=fallback_used,
                      latency_ms=result.latency_ms, cost_usd=round(cost, 6),
                      tokens=result.total_tokens)
            return outcome

        # ---- 3. everything failed -------------------------------------
        REQUESTS.labels(team, req.model, "none", "error").inc()
        log_event(logger, "all_targets_failed", request_id=request_id, team=team,
                  model=req.model, attempts=attempts, errors=errors)
        self.store.record(UsageRecord(
            request_id=request_id, team=team, virtual_model=req.model,
            provider="none", upstream_model="none", status="error"))
        raise NoTargetAvailable(
            f"all targets failed for model '{req.model}'", attempts, errors)

    # ------------------------------------------------------------------
    def _build(self, req: ChatRequest, result: ProviderResult, request_id: str,
               team: str, *, attempts: list[str], cached: bool, fallback_used: bool,
               cost_usd: float) -> RouteOutcome:
        response = ChatResponse(
            model=req.model,
            choices=[Choice(message=Message(role="assistant", content=result.text))],
            usage=Usage(prompt_tokens=result.prompt_tokens,
                        completion_tokens=result.completion_tokens,
                        total_tokens=result.total_tokens),
            gateway=GatewayMeta(
                request_id=request_id, provider=result.provider,
                upstream_model=result.model, cached=cached, attempts=attempts,
                fallback_used=fallback_used, latency_ms=result.latency_ms,
                cost_usd=round(cost_usd, 6), team=team),
        )
        return RouteOutcome(response=response, result=result, cached=cached)

    def _record(self, outcome: RouteOutcome, team: str, virtual_model: str,
                status: str) -> None:
        meta = outcome.response.gateway
        self.store.record(UsageRecord(
            request_id=meta.request_id, team=team, virtual_model=virtual_model,
            provider=meta.provider, upstream_model=meta.upstream_model,
            prompt_tokens=outcome.result.prompt_tokens,
            completion_tokens=outcome.result.completion_tokens,
            cost_usd=meta.cost_usd, latency_ms=meta.latency_ms,
            cached=meta.cached, fallback_used=meta.fallback_used, status=status))
