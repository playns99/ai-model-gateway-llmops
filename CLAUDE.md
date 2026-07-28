# CLAUDE.md — AI Model Gateway

Context for any AI agent or developer working in this repo. Read this first.

> **Public repo.** Never commit secrets. Provider credentials come from the
> environment (`.env`, git-ignored); virtual API keys live in
> `config/gateway.yaml` and are demo values only — real deployments should load
> them from a vault.

---

## 1. What this is

A **production LLM gateway**: one OpenAI-compatible endpoint in front of many
model providers, adding routing, automatic fallback, response caching, per-team
cost metering + budget enforcement, rate limiting, and Prometheus/JSON
observability.

Project #1 of a portfolio positioned at **AI Platform & Reliability
Engineering** (see `Resume/AI-Cloud-Projects-Build-Sequence.md` in the author's
notes). Later projects (semantic cache, eval harness, SRE-for-AI) are designed
to plug into this one.

**Design principle:** everything operational is *configuration, not code*.
Adding a model, provider, team or budget is a YAML edit.

---

## 2. Tech stack

- **Python 3.11+**, FastAPI + Uvicorn, Pydantic v2
- `httpx` (async provider calls), `PyYAML` (config), `prometheus-client` (metrics)
- **SQLite** usage ledger (stdlib) — swap for Postgres by reimplementing `store.py`
- Tests: `pytest` + `pytest-asyncio` (`asyncio_mode = auto`)
- No frontend, no build toolchain.

---

## 3. Architecture / request flow

```
POST /v1/chat/completions
  → resolve_team()            auth: Bearer key → team           (401)
  → RateLimiter.allow()       sliding window per team           (429)
  → BudgetManager.check()     month-to-date vs cap              (402)
  → Router.route()
        1. cache lookup            → hit: return, cost $0
        2. config.targets_for()    → ordered [provider/model] chain
        3. try each target         → ProviderError.retryable? next : stop
        4. price → cache → meter → record to ledger
  → ChatResponse (+ `gateway` telemetry block)                  (200 / 502)
```

---

## 4. Repository layout

| Path | Role |
|---|---|
| `gateway/schemas.py` | Pydantic models. `ChatRequest`/`ChatResponse` are OpenAI-shaped; `GatewayMeta` is the extra telemetry block. `ProviderResult` is the normalised internal result. |
| `gateway/config.py` | Loads/validates `config/gateway.yaml`. `Config.targets_for()` resolves a virtual model → fallback chain. `${ENV}` expansion. |
| `gateway/providers/base.py` | `Provider` ABC + `ProviderError(retryable=…)` — the retryable flag drives fallback. |
| `gateway/providers/mock.py` | **Key to testability.** Behaviour driven by model name: `mock-good`, `mock-fail` (retryable), `mock-badrequest` (non-retryable), `mock-slow`. Lets the whole system run with no API keys. |
| `gateway/providers/openai.py` | OpenAI + any OpenAI-compatible server (vLLM/Groq/…) via `base_url`; `AzureOpenAIProvider` subclass for Azure's deployment URLs + `api-key` header. |
| `gateway/providers/anthropic.py` | Claude Messages API (system prompt is a top-level field; `max_tokens` is required). |
| `gateway/providers/ollama.py` | Local models, free — the "last resort" fallback tier. |
| `gateway/cache.py` | `cache_key()` (sha256 of model+messages+params) + `ResponseCache` (TTL + LRU + hit/miss stats). |
| `gateway/governance.py` | `BudgetManager` (month-to-date spend vs cap, short-lived cache, optimistic `add()`) and `RateLimiter` (sliding window). |
| `gateway/store.py` | SQLite usage ledger: `record()`, `month_spend()`, `summary()`, `recent()`. |
| `gateway/observability.py` | Prometheus metrics + JSON logger. Degrades to no-op stubs if `prometheus_client` is missing. |
| `gateway/router.py` | **The core.** Cache → chain dispatch → fallback → pricing → metrics → ledger. Raises `NoTargetAvailable` when everything fails. |
| `gateway/main.py` | FastAPI app + `create_app()` factory (tests inject config path, temp DB, mock providers). |
| `config/gateway.yaml` | Routes, pricing, cache, rate limits, budgets, virtual keys. |
| `tests/` | 56 tests, all offline. `conftest.py` has the fixtures; `fixtures/test_gateway.yaml` is the test config. |
| `demo/demo.py` | Narrated 10-step walkthrough (`make demo`). |
| `bench/benchmark.py` | Cache-off vs cache-on cost/latency benchmark (`make bench`). |
| `Makefile` | `install demo test bench run smoke docker-build docker-run clean`. |
| `Dockerfile`, `docker-compose.yml`, `ops/prometheus.yml` | Container + Prometheus/Grafana stack. |

---

## 5. Key behaviours & invariants

1. **Fallback is only for retryable failures.** 5xx / timeouts / 429 → try the
   next target. 4xx (bad request) → **stop immediately**; another provider will
   fail identically. This is enforced by `ProviderError.retryable` and covered
   by `test_no_fallback_on_non_retryable_failure`.
2. **Providers without credentials are skipped**, not attempted
   (`Provider.available()`), so a partly-configured gateway still serves.
3. **Cache hits cost $0** and report *cache-serve* latency, not the original
   upstream latency (otherwise metrics would lie about cache speed).
4. **Cost is computed from `config.pricing`**, never from provider responses —
   one source of truth, and unknown models are free (`Price()` defaults to 0).
5. **Budgets are checked before spend** and are per *team* (derived from the
   API key). `hard_limit: false` = warn-only.
6. **Every request is recorded**, including failures (`status="error"`) and
   cache hits (`status="cache_hit"`), so the ledger reconciles with reality.
7. **Sessions/limits are in-memory** → run **one replica** as-is; see Roadmap
   for Redis-backed multi-replica.

---

## 6. Running & testing

```bash
make install      # venv + deps
make demo         # narrated proof it works (no API keys)
make test         # 56 tests, offline
make bench        # cost/latency numbers for the README/blog
make run          # live server on :8080
```

Everything is provable offline because of the **mock provider** — that's a
deliberate design choice, not a shortcut. Keep it that way: new features should
come with a mock-backed test.

---

## 7. How to extend

- **New provider:** implement `Provider.chat()` + `available()` in
  `gateway/providers/`, register it in `providers/__init__.py::build_registry()`,
  add pricing to the YAML. Nothing else changes.
- **New route/model/team/budget:** edit `config/gateway.yaml` only.
- **Semantic cache (portfolio project #2):** replace `cache_key()`/`get()` with
  an embedding-similarity lookup. `router.py` calls only `cache.get/set`, so the
  swap is contained.
- **Postgres ledger:** reimplement `UsageStore`'s five methods.
- **Streaming:** currently returns 400. Add SSE passthrough in
  `main.chat_completions` + a `stream()` method on `Provider`.

---

## 8. Gotchas

1. **`asyncio_mode = auto`** is set in `pyproject.toml` — async tests need no
   decorator. Don't add `@pytest.mark.asyncio`.
2. **`UsageStore` uses `check_same_thread=False`**; all writes go through a
   `threading.Lock` because FastAPI serves sync endpoints on a threadpool.
3. **`BudgetManager` caches spend for ~5s** and `add()`s optimistically, so a
   burst can slightly overshoot a cap. Tests use `cache_ttl=0`.
4. **Metrics are process-global** (`prometheus_client` default registry) —
   creating multiple apps in one process shares counters. Fine for tests.
5. **`TestClient` triggers lifespan**, which is where `app.state.gw` is built —
   always use it as a context manager (`with TestClient(app) as c:`).
6. Mock model names are **behavioural contracts** used by tests and the demo —
   renaming `mock-fail` / `mock-badrequest` breaks both.

---

## 9. Status

- ✅ Routing + fallback, caching, cost metering, budgets, rate limiting, auth
- ✅ OpenAI / Anthropic / Azure OpenAI / Ollama / mock providers
- ✅ Prometheus metrics + JSON logs, admin API, SQLite ledger
- ✅ 56 offline tests, demo, benchmark, Docker, compose, CI
- ⏳ Streaming, semantic cache, Redis/Postgres backends, guardrails (see README roadmap)
