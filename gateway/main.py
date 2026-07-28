"""FastAPI application — the public face of the gateway.

The chat endpoint is **OpenAI-compatible**, so any existing client works by
changing one line:

    client = OpenAI(base_url="http://localhost:8080/v1", api_key="sk-gw-demo")

Admin endpoints expose the things a platform team actually needs: live cost by
team, budget headroom, cache effectiveness, and Prometheus metrics.
"""

from __future__ import annotations

import os
import time
import uuid
from contextlib import asynccontextmanager
from dataclasses import dataclass
from pathlib import Path

from fastapi import Depends, FastAPI, Header, HTTPException, Request, Response
from fastapi.responses import JSONResponse

from .cache import ResponseCache
from .config import Config, ConfigError, load_config
from .governance import BudgetManager, RateLimiter
from .observability import (BUDGET_REJECTIONS, BUDGET_USED, RATE_LIMITED,
                            get_logger, log_event, metrics_payload)
from .providers import Provider, build_registry
from .router import NoTargetAvailable, Router
from .schemas import ChatRequest, ChatResponse
from .store import UsageStore

logger = get_logger("gateway.api")
VERSION = "0.1.0"


@dataclass
class AppState:
    config: Config
    providers: dict[str, Provider]
    cache: ResponseCache
    store: UsageStore
    budgets: BudgetManager
    limiter: RateLimiter
    router: Router
    started_at: float


def build_state(config_path: str | Path | None = None,
                db_path: str | None = None,
                providers: dict[str, Provider] | None = None) -> AppState:
    config = load_config(config_path)
    provs = providers if providers is not None else build_registry()
    cache = ResponseCache(ttl_seconds=config.cache.ttl_seconds,
                          max_entries=config.cache.max_entries,
                          enabled=config.cache.enabled)
    store = UsageStore(db_path or os.environ.get("GATEWAY_DB", "data/usage.db"))
    budgets = BudgetManager(store)
    limiter = RateLimiter(requests_per_minute=config.rate_limit.requests_per_minute,
                          enabled=config.rate_limit.enabled)
    router = Router(config=config, providers=provs, cache=cache, store=store)
    return AppState(config=config, providers=provs, cache=cache, store=store,
                    budgets=budgets, limiter=limiter, router=router,
                    started_at=time.time())


def create_app(config_path: str | Path | None = None,
               db_path: str | None = None,
               providers: dict[str, Provider] | None = None) -> FastAPI:
    """App factory — tests inject a mock provider registry and a temp DB."""

    @asynccontextmanager
    async def lifespan(app: FastAPI):
        state = build_state(config_path, db_path, providers)
        app.state.gw = state
        log_event(logger, "gateway_started", version=VERSION,
                  routes=sorted(state.config.routes),
                  providers=sorted(state.providers),
                  cache_enabled=state.cache.enabled)
        yield
        state.store.close()

    app = FastAPI(title="AI Model Gateway", version=VERSION, lifespan=lifespan,
                  description="A production LLM gateway: routing, fallback, caching, "
                              "cost governance and SRE-grade observability.")

    # ---------------- auth ----------------
    def resolve_team(request: Request, authorization: str | None = Header(default=None)) -> str:
        cfg: Config = request.app.state.gw.config
        key = None
        if authorization and authorization.lower().startswith("bearer "):
            key = authorization[7:].strip()
        if not cfg.auth_required:
            return cfg.team_for_key(key) or "public"
        team = cfg.team_for_key(key)
        if not team:
            raise HTTPException(status_code=401, detail={
                "error": {"message": "Missing or invalid API key. Send "
                                     "'Authorization: Bearer <key>'.",
                          "type": "authentication_error"}})
        return team

    # ---------------- chat ----------------
    @app.post("/v1/chat/completions", response_model=ChatResponse,
              response_model_exclude_none=True)
    async def chat_completions(req: ChatRequest, request: Request,
                               team: str = Depends(resolve_team)) -> ChatResponse:
        gw: AppState = request.app.state.gw
        request_id = f"req_{uuid.uuid4().hex[:16]}"

        if req.stream:
            raise HTTPException(status_code=400, detail={
                "error": {"message": "Streaming is not supported yet — set stream=false.",
                          "type": "invalid_request_error"}})

        # rate limit
        allowed, remaining = gw.limiter.allow(team)
        if not allowed:
            RATE_LIMITED.labels(team).inc()
            raise HTTPException(status_code=429, detail={
                "error": {"message": f"Rate limit exceeded for team '{team}' "
                                     f"({gw.limiter.rpm} req/min).",
                          "type": "rate_limit_error"}})

        # budget
        budget = gw.config.budget_for(team)
        status = gw.budgets.check(team, budget)
        if budget.monthly_usd:
            BUDGET_USED.labels(team).set(min(1.0, status.spent_usd / budget.monthly_usd))
        if not status.allowed:
            BUDGET_REJECTIONS.labels(team).inc()
            log_event(logger, "budget_rejected", team=team, spent=status.spent_usd,
                      limit=status.limit_usd)
            raise HTTPException(status_code=402, detail={
                "error": {"message": status.reason, "type": "budget_exceeded",
                          "spent_usd": round(status.spent_usd, 6),
                          "limit_usd": status.limit_usd}})

        try:
            outcome = await gw.router.route(req, team=team, request_id=request_id)
        except ConfigError as exc:
            raise HTTPException(status_code=400, detail={
                "error": {"message": str(exc), "type": "invalid_request_error"}})
        except NoTargetAvailable as exc:
            raise HTTPException(status_code=502, detail={
                "error": {"message": str(exc), "type": "upstream_error",
                          "attempts": exc.attempts, "errors": exc.errors}})

        gw.budgets.add(team, outcome.response.gateway.cost_usd)
        return outcome.response

    # ---------------- discovery ----------------
    @app.get("/v1/models")
    async def list_models(request: Request):
        cfg: Config = request.app.state.gw.config
        return {"object": "list", "data": [
            {"id": name, "object": "model", "owned_by": "gateway",
             "targets": [str(t) for t in chain]}
            for name, chain in sorted(cfg.routes.items())]}

    # ---------------- ops ----------------
    @app.get("/healthz")
    async def healthz(request: Request):
        gw: AppState = request.app.state.gw
        return {"status": "ok", "version": VERSION,
                "uptime_seconds": round(time.time() - gw.started_at, 1),
                "routes": len(gw.config.routes),
                "providers": {n: p.available() for n, p in gw.providers.items()}}

    @app.get("/metrics")
    async def metrics():
        payload, content_type = metrics_payload()
        return Response(content=payload, media_type=content_type)

    # ---------------- admin ----------------
    @app.get("/admin/usage")
    async def usage(request: Request, month: str | None = None,
                    team: str = Depends(resolve_team)):
        return request.app.state.gw.store.summary(month)

    @app.get("/admin/usage/recent")
    async def usage_recent(request: Request, limit: int = 25,
                           team: str = Depends(resolve_team)):
        return {"records": request.app.state.gw.store.recent(min(limit, 500))}

    @app.get("/admin/budgets")
    async def budgets(request: Request, team: str = Depends(resolve_team)):
        gw: AppState = request.app.state.gw
        teams = sorted({k.team for k in gw.config.keys.values()} | set(gw.config.budgets))
        out = []
        for t in teams:
            status = gw.budgets.check(t, gw.config.budget_for(t))
            out.append({"team": t, "spent_usd": round(status.spent_usd, 6),
                        "limit_usd": status.limit_usd, "used_pct": status.used_pct,
                        "remaining_usd": (None if status.limit_usd == 0
                                          else round(status.remaining_usd, 6)),
                        "allowed": status.allowed})
        return {"budgets": out}

    @app.get("/admin/cache")
    async def cache_stats(request: Request, team: str = Depends(resolve_team)):
        return request.app.state.gw.cache.stats()

    @app.delete("/admin/cache")
    async def cache_clear(request: Request, team: str = Depends(resolve_team)):
        request.app.state.gw.cache.clear()
        return {"cleared": True}

    # ---------------- errors ----------------
    @app.exception_handler(HTTPException)
    async def http_error(request: Request, exc: HTTPException):
        detail = exc.detail
        if isinstance(detail, dict) and "error" in detail:
            return JSONResponse(status_code=exc.status_code, content=detail)
        return JSONResponse(status_code=exc.status_code,
                            content={"error": {"message": str(detail),
                                               "type": "gateway_error"}})

    return app


app = create_app()


def main() -> None:  # `python -m gateway.main`
    import uvicorn
    uvicorn.run("gateway.main:app", host="0.0.0.0",
                port=int(os.environ.get("PORT", "8080")), reload=False)


if __name__ == "__main__":
    main()
