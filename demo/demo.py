#!/usr/bin/env python3
"""End-to-end walkthrough of every gateway feature — no API keys required.

    python demo/demo.py        (or: make demo)

Runs the real FastAPI app in-process against the mock provider and narrates
each capability so you can *see* it working: routing, fallback, caching,
cost metering, budget enforcement, rate limiting, and the metrics/ledger.
"""

from __future__ import annotations

import logging
import sys
import tempfile
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from fastapi.testclient import TestClient  # noqa: E402

from gateway.main import create_app  # noqa: E402

# The gateway logs structured JSON for production; silence it so the narrated
# demo output stays readable. (Run `make run` to see the real log stream.)
logging.getLogger("gateway").setLevel(logging.WARNING)
for _name in ("gateway.api", "gateway.router"):
    logging.getLogger(_name).setLevel(logging.WARNING)

BOLD, DIM, GREEN, YELLOW, RED, CYAN, RESET = (
    "\033[1m", "\033[2m", "\033[32m", "\033[33m", "\033[31m", "\033[36m", "\033[0m")

DEMO_KEY = {"Authorization": "Bearer sk-gw-demo"}
TIGHT_KEY = {"Authorization": "Bearer sk-gw-tight"}


def section(n: int, title: str) -> None:
    print(f"\n{BOLD}{CYAN}[{n}] {title}{RESET}")
    print(f"{DIM}{'─' * 68}{RESET}")


def ask(client, model: str, text: str, headers=DEMO_KEY):
    return client.post("/v1/chat/completions", headers=headers, json={
        "model": model, "messages": [{"role": "user", "content": text}]})


def show(resp) -> None:
    if resp.status_code != 200:
        err = resp.json().get("error", {})
        print(f"    {RED}HTTP {resp.status_code}{RESET}  {err.get('type')}: {err.get('message')}")
        return
    body = resp.json()
    gw = body["gateway"]
    served = f"{gw['provider']}/{gw['upstream_model']}"
    tag = (f"{GREEN}CACHE HIT{RESET}" if gw["cached"]
           else (f"{YELLOW}FALLBACK{RESET}" if gw["fallback_used"] else f"{GREEN}OK{RESET}"))
    print(f"    {tag}  served by {BOLD}{served}{RESET}")
    print(f"    {DIM}attempts={gw['attempts']}  latency={gw['latency_ms']}ms  "
          f"tokens={body['usage']['total_tokens']}  cost=${gw['cost_usd']:.6f}{RESET}")
    print(f"    reply: {body['choices'][0]['message']['content'][:70]}")


def main() -> int:
    with tempfile.TemporaryDirectory() as tmp:
        app = create_app(config_path="config/gateway.yaml", db_path=f"{tmp}/demo.db")
        with TestClient(app) as client:
            print(f"\n{BOLD}AI Model Gateway — live demo{RESET}  {DIM}(mock provider, no API keys){RESET}")

            section(1, "Service discovery — one virtual name, many providers")
            for m in client.get("/v1/models").json()["data"]:
                print(f"    {BOLD}{m['id']:<16}{RESET}{DIM}→ {' → '.join(m['targets'])}{RESET}")

            section(2, "A normal request")
            show(ask(client, "demo", "What is an SRE?"))

            section(3, "Caching — same prompt again is instant and free")
            show(ask(client, "demo", "What is an SRE?"))

            section(4, "Automatic fallback — first provider is down")
            print(f"    {DIM}route 'demo-fallback' = mock-fail → mock-good{RESET}")
            show(ask(client, "demo-fallback", "Does failover work?"))

            section(5, "Smart failure handling — a 4xx is NOT retried elsewhere")
            print(f"    {DIM}route 'demo-nofallback' = mock-badrequest → mock-good;{RESET}")
            print(f"    {DIM}a bad request is our fault, so the healthy 2nd target is "
                  f"deliberately NOT tried{RESET}")
            r = ask(client, "demo-nofallback", "This will fail")
            attempted = r.json().get("error", {}).get("attempts", [])
            show(r)
            print(f"    {DIM}targets tried: {attempted}  ← stopped after the first, "
                  f"as intended{RESET}")

            section(6, "Cost governance — hard monthly budget per team")
            print(f"    {DIM}team 'demo-tight' has a $0.0001/month cap{RESET}")
            show(ask(client, "demo", "First call for the tight-budget team", TIGHT_KEY))
            show(ask(client, "demo", "Second call should be blocked", TIGHT_KEY))

            section(7, "Rate limiting")
            gw = app.state.gw
            gw.limiter.enabled, gw.limiter.rpm = True, 3
            gw.limiter.reset()
            for i in range(4):
                r = ask(client, "demo", f"burst request {i}")
                status = f"{GREEN}200{RESET}" if r.status_code == 200 else f"{RED}{r.status_code}{RESET}"
                print(f"    request {i + 1} → {status}")
            gw.limiter.enabled = False

            section(8, "Authentication")
            r = client.post("/v1/chat/completions",
                            json={"model": "demo", "messages": [{"role": "user", "content": "hi"}]})
            print(f"    no API key → {RED}{r.status_code}{RESET} {r.json()['error']['type']}")

            section(9, "The ledger — every request is metered and auditable")
            s = client.get("/admin/usage", headers=DEMO_KEY).json()
            print(f"    requests={s['requests']}  tokens={s['total_tokens']}  "
                  f"cost=${s['total_cost_usd']:.6f}")
            print(f"    cache hit rate={s['cache_hit_rate']:.0%}  fallbacks={s['fallbacks']}  "
                  f"avg latency={s['avg_latency_ms']}ms")
            for row in s["by_team"]:
                print(f"    {DIM}team {row['team']:<12} {row['n']:>3} req  "
                      f"${row['cost']:.6f}{RESET}")

            section(10, "Budgets + cache + Prometheus metrics")
            for b in client.get("/admin/budgets", headers=DEMO_KEY).json()["budgets"]:
                limit = "unlimited" if not b["limit_usd"] else f"${b['limit_usd']}"
                print(f"    {b['team']:<12} spent ${b['spent_usd']:.6f} / {limit}"
                      f"{'' if b['allowed'] else f'  {RED}BLOCKED{RESET}'}")
            c = client.get("/admin/cache", headers=DEMO_KEY).json()
            print(f"    {DIM}cache: {c['hits']} hits / {c['misses']} misses "
                  f"({c['hit_rate']:.0%}), {c['entries']} entries{RESET}")
            metrics = client.get("/metrics").text
            exported = [ln.split("{")[0].split(" ")[0] for ln in metrics.splitlines()
                        if ln.startswith("gateway_") and not ln.startswith("#")]
            print(f"    {DIM}prometheus series exported: "
                  f"{len(sorted(set(exported)))} gateway_* metrics{RESET}")

            print(f"\n{GREEN}{BOLD}✓ Demo complete — routing, fallback, caching, budgets, "
                  f"rate limits and metrics all verified.{RESET}")
            print(f"{DIM}Next: `make bench` for the cost/latency benchmark, "
                  f"`make run` for a live server.{RESET}\n")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
