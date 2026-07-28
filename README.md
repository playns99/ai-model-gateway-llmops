# AI Model Gateway

**A production LLM gateway: routing, automatic fallback, caching, per-team cost governance and SRE-grade observability — behind one OpenAI-compatible API.**

[![CI](https://github.com/playns99/ai-model-gateway-llmops/actions/workflows/ci.yml/badge.svg)](https://github.com/playns99/ai-model-gateway-llmops/actions/workflows/ci.yml)
![Python](https://img.shields.io/badge/python-3.11%2B-blue)
![License](https://img.shields.io/badge/license-MIT-green)

LLM calls are easy to make and hard to *operate*. In production you quickly need
answers to: What happens when a provider has an outage? Who is spending what?
Why is p95 latency 4 seconds? Can we cut the bill without changing the app?

This gateway is the control plane that answers those questions. Point your
existing OpenAI client at it and change nothing else:

```python
from openai import OpenAI

client = OpenAI(base_url="http://localhost:8080/v1", api_key="sk-gw-demo")
client.chat.completions.create(
    model="smart",                       # a *virtual* model, not a vendor's
    messages=[{"role": "user", "content": "Why did my pod restart?"}],
)
```

`smart` might be Claude today, GPT-4o during an Anthropic outage, and a local
Llama when both are down. The application never knows.

---

## Benchmark — what it actually buys you

Reproducible on any laptop with `make bench` (no API keys, no spend):
1,000 requests, 40% repeated prompts, 8ms simulated upstream.

| Metric | Cache OFF | Cache ON | Δ |
|---|---:|---:|---|
| Cost (USD) | $0.0986 | $0.0646 | **−34.5%** |
| Mean latency | 10.31 ms | 6.10 ms | **−40.8%** |
| Throughput | 96.8 req/s | 163.6 req/s | **+69%** |
| Cache hit rate | 0% | 43.3% | — |

> Extrapolated to **1M requests/month** on the same traffic mix: **$164.39 → $107.70**.
> Routing overhead is sub-millisecond; the win is *avoided upstream calls*.

---

## What it does

| Capability | Why it matters |
|---|---|
| **OpenAI-compatible API** | Drop-in: change `base_url`, keep every existing client and SDK. |
| **Virtual models + routing** | `smart` / `fast` / `local` map to provider chains defined in YAML. Swap vendors without touching app code. |
| **Automatic fallback** | Retryable failures (5xx, timeouts, 429) cascade to the next provider. A 4xx does **not** — that's your bug, and another vendor won't fix it. |
| **Response caching** | Exact-match TTL + LRU cache. The single biggest cost lever on repetitive traffic. |
| **Per-team cost metering** | Every request is priced from a config-driven price list and written to an auditable ledger. |
| **Budget enforcement** | Hard monthly caps per team return HTTP 402 *before* the spend happens. Soft budgets warn without blocking. |
| **Rate limiting** | Sliding-window limits per team. |
| **Observability** | Prometheus metrics (latency histograms, cost, tokens, cache, fallbacks, errors) + structured JSON logs. |
| **Multi-provider** | OpenAI, Anthropic, Azure OpenAI, Ollama, and any OpenAI-compatible server (vLLM, Groq, Together…). |

---

## Architecture

```
                       ┌──────────────────────────────────────────────┐
  OpenAI SDK  ────────▶│  POST /v1/chat/completions   (OpenAI-shaped)  │
  curl / LangChain     └───────────────────┬──────────────────────────┘
                                           │
                    ┌──────────────────────▼───────────────────────┐
                    │  auth  →  rate limit  →  budget check        │  402 / 429
                    └──────────────────────┬───────────────────────┘
                                           │
                    ┌──────────────────────▼───────────────────────┐
                    │                 ROUTER                       │
                    │  1. cache lookup ─── hit ──▶ return ($0, ~0ms)│
                    │  2. resolve virtual model → target chain      │
                    │  3. try target → retryable error? → next      │
                    │  4. price, meter, cache, record               │
                    └───┬───────────┬───────────┬──────────┬────────┘
                        │           │           │          │
                   ┌────▼───┐ ┌─────▼────┐ ┌────▼────┐ ┌───▼────┐
                   │Anthropic│ │  OpenAI  │ │  Azure  │ │ Ollama │  ← providers
                   └────────┘ └──────────┘ └─────────┘ └────────┘
                        │
     ┌──────────────────┴───────────────────────────────────────┐
     │  usage ledger (SQLite)   ·   Prometheus /metrics          │
     │  → cost by team/model    ·   latency, errors, hit rate    │
     └───────────────────────────────────────────────────────────┘
```

**Design principle:** everything operational is *configuration*, not code. Adding
a model, a provider, a team or a budget is a YAML edit.

---

## See it working in 5 minutes

No API keys required — the `demo-*` routes run on a built-in mock provider.

```bash
git clone https://github.com/playns99/ai-model-gateway-llmops.git
cd ai-model-gateway-llmops

make demo     # narrated end-to-end walkthrough of every feature
make test     # 56 tests
make bench    # the cost/latency benchmark above
make run      # live server on http://localhost:8080
```

`make demo` proves, in order: service discovery → a normal request → a cache hit
→ automatic fallback → *no* fallback on a 4xx → a hard budget returning 402 →
rate limiting → auth → the usage ledger → budgets, cache stats and Prometheus.

### Try the live server

```bash
make run          # terminal 1

curl -s http://localhost:8080/healthz

curl -s -X POST http://localhost:8080/v1/chat/completions \
  -H "Authorization: Bearer sk-gw-demo" -H "Content-Type: application/json" \
  -d '{"model":"demo","messages":[{"role":"user","content":"hello"}]}'
```

Every response carries a `gateway` block — the observability surface:

```json
{
  "choices": [{ "message": { "role": "assistant", "content": "…" } }],
  "usage": { "prompt_tokens": 12, "completion_tokens": 9, "total_tokens": 21 },
  "gateway": {
    "request_id": "req_7028267b1cfd4d7e",
    "provider": "anthropic",
    "upstream_model": "claude-opus-4-8",
    "cached": false,
    "attempts": ["anthropic/claude-opus-4-8"],
    "fallback_used": false,
    "latency_ms": 812.4,
    "cost_usd": 0.000142,
    "team": "platform"
  }
}
```

---

## Using real providers

```bash
cp .env.example .env      # add OPENAI_API_KEY / ANTHROPIC_API_KEY / Azure / Ollama
make run
```

Then call the real routes (`smart`, `fast`, `local`). Providers with no
credentials are skipped automatically, so a partially-configured gateway still
serves whatever it can.

**Fully offline?** Install [Ollama](https://ollama.com), `ollama pull llama3.2`,
and use `model: "local"` — a complete LLM gateway with zero API spend.

---

## Configuration

Everything lives in [`config/gateway.yaml`](config/gateway.yaml):

```yaml
routes:
  smart:                                    # what clients ask for
    - {provider: anthropic, model: claude-opus-4-8}
    - {provider: openai,    model: gpt-4o}   # fallback
    - {provider: ollama,    model: llama3.2} # free local last resort

pricing:                                    # USD per 1M tokens → cost metering
  claude-opus-4-8: {input: 5.00, output: 25.00}

budgets:
  teams:
    platform: {monthly_usd: 500, hard_limit: true}

keys:
  - {key: sk-gw-platform, team: platform}   # virtual key → team → budget
```

Secrets are **never** in YAML — providers read them from the environment.

---

## API

| Endpoint | Purpose |
|---|---|
| `POST /v1/chat/completions` | OpenAI-compatible chat (the main path) |
| `GET /v1/models` | List virtual models and their fallback chains |
| `GET /healthz` | Liveness + which providers are configured |
| `GET /metrics` | Prometheus metrics |
| `GET /admin/usage` | Cost/token/latency summary, by team and model |
| `GET /admin/usage/recent` | Recent request ledger |
| `GET /admin/budgets` | Budget headroom per team |
| `GET /admin/cache` · `DELETE /admin/cache` | Cache stats / flush |

---

## Observability

```bash
docker compose up --build
# gateway    → localhost:8080
# prometheus → localhost:9090
# grafana    → localhost:3000  (admin/admin)
```

Exported metrics include `gateway_requests_total`,
`gateway_request_latency_seconds` (histogram), `gateway_cost_usd_total`,
`gateway_tokens_total`, `gateway_cache_hits_total`, `gateway_fallbacks_total`,
`gateway_upstream_errors_total`, `gateway_budget_rejections_total` — enough to
put real **SLOs on an LLM platform** (availability, latency, and cost per team).

---

## Testing

```bash
make test
```

56 tests covering config resolution, cache semantics (TTL/LRU/keying), routing
and fallback logic, budget + rate-limit enforcement, and the full HTTP surface.
All run against the mock provider — **no API keys, no network, no spend** — so
CI is fast and deterministic.

---

## Deploy

```bash
docker build -t ai-model-gateway .
docker run -p 8080:8080 --env-file .env -v gateway-data:/data ai-model-gateway
```

Runs as a non-root user with a healthcheck; the usage ledger lives on a volume
so cost history survives redeploys. Any container platform works — Kubernetes,
Azure Container Apps, ECS, Cloud Run.

---

## Roadmap

- [ ] Streaming (SSE) passthrough
- [ ] **Semantic caching** (embedding similarity, not just exact match)
- [ ] Redis-backed cache + distributed rate limiting for multi-replica
- [ ] Postgres usage ledger
- [ ] Guardrails: PII redaction + prompt-injection filtering
- [ ] Grafana dashboard JSON in-repo

---

## Why I built this

Part of a portfolio at the intersection of **cloud/platform engineering and AI**.
Models get the attention; the gateway, the cost controls and the reliability
layer are what actually make AI safe to run in production — and that's the gap
this fills.

MIT licensed. Issues and PRs welcome.
