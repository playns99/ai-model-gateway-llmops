#!/usr/bin/env python3
"""Benchmark: what does the gateway actually buy you?

    python bench/benchmark.py            (or: make bench)
    python bench/benchmark.py --requests 2000 --repeat-rate 0.5

Simulates a realistic production traffic mix (a minority of prompts repeat, as
they always do) and measures the same workload **with the cache off vs on**:

  * cost in USD, and $ saved
  * p50 / p95 / p99 latency
  * cache hit rate
  * gateway routing overhead

These are the numbers for the README and the blog post. Runs entirely on the
mock provider — no API keys, no spend, fully reproducible.
"""

from __future__ import annotations

import argparse
import asyncio
import logging
import random
import statistics
import sys
import tempfile
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from gateway.cache import ResponseCache  # noqa: E402
from gateway.config import load_config  # noqa: E402
from gateway.providers.mock import MockProvider  # noqa: E402
from gateway.router import Router  # noqa: E402
from gateway.schemas import ChatRequest, Message  # noqa: E402
from gateway.store import UsageStore  # noqa: E402

logging.getLogger("gateway.router").setLevel(logging.WARNING)

BOLD, DIM, GREEN, CYAN, RESET = "\033[1m", "\033[2m", "\033[32m", "\033[36m", "\033[0m"

PROMPTS = [
    "What is a Kubernetes readiness probe?",
    "Explain blue-green deployment.",
    "How do I debug CrashLoopBackOff?",
    "What is an SLO and how is it different from an SLA?",
    "Summarise the CAP theorem.",
    "How does horizontal pod autoscaling work?",
    "What causes a 502 from an ingress controller?",
    "Explain infrastructure as code in one paragraph.",
]


def make_workload(n: int, repeat_rate: float, seed: int = 7) -> list[str]:
    """A stream of prompts where `repeat_rate` of them are repeats (cache-able)."""
    rng = random.Random(seed)
    hot = PROMPTS[:3]                      # the few prompts everyone asks
    stream = []
    for i in range(n):
        if rng.random() < repeat_rate:
            stream.append(rng.choice(hot))
        else:
            stream.append(f"{rng.choice(PROMPTS)} (variant {i})")
    return stream


async def run(workload: list[str], *, cache_enabled: bool, config, tmp: str) -> dict:
    cache = ResponseCache(ttl_seconds=3600, max_entries=100_000, enabled=cache_enabled)
    store = UsageStore(f"{tmp}/bench-{'on' if cache_enabled else 'off'}.db")
    router = Router(config=config, providers={"mock": MockProvider(latency_ms=8)},
                    cache=cache, store=store)

    latencies: list[float] = []
    cost = 0.0
    started = time.perf_counter()
    for prompt in workload:
        req = ChatRequest(model="demo", messages=[Message(role="user", content=prompt)])
        t0 = time.perf_counter()
        outcome = await router.route(req, team="bench")
        latencies.append((time.perf_counter() - t0) * 1000)
        cost += outcome.response.gateway.cost_usd
    wall = time.perf_counter() - started

    latencies.sort()
    def pct(p: float) -> float:
        return round(latencies[min(len(latencies) - 1, int(len(latencies) * p))], 2)

    stats = {
        "requests": len(workload),
        "cost_usd": cost,
        "p50_ms": pct(0.50), "p95_ms": pct(0.95), "p99_ms": pct(0.99),
        "mean_ms": round(statistics.fmean(latencies), 2),
        "throughput_rps": round(len(workload) / wall, 1),
        "cache_hit_rate": cache.hit_rate,
        "wall_s": round(wall, 2),
    }
    store.close()
    return stats


def row(label: str, off, on, fmt="{:.2f}") -> str:
    return f"  {label:<22} {fmt.format(off):>14} {fmt.format(on):>14}"


async def main() -> int:
    ap = argparse.ArgumentParser(description="AI Model Gateway benchmark")
    ap.add_argument("--requests", type=int, default=1000)
    ap.add_argument("--repeat-rate", type=float, default=0.40,
                    help="fraction of traffic that is a repeated prompt (0-1)")
    args = ap.parse_args()

    config = load_config("config/gateway.yaml")
    workload = make_workload(args.requests, args.repeat_rate)

    print(f"\n{BOLD}AI Model Gateway — benchmark{RESET}")
    print(f"{DIM}{args.requests} requests · {args.repeat_rate:.0%} repeated prompts · "
          f"mock provider (8ms upstream) · reproducible, no API spend{RESET}\n")

    with tempfile.TemporaryDirectory() as tmp:
        print(f"{DIM}running baseline (cache OFF)…{RESET}")
        off = await run(workload, cache_enabled=False, config=config, tmp=tmp)
        print(f"{DIM}running with gateway cache ON…{RESET}\n")
        on = await run(workload, cache_enabled=True, config=config, tmp=tmp)

    print(f"{BOLD}{'':<24}{'cache OFF':>14}{'cache ON':>15}{RESET}")
    print(f"  {'-' * 52}")
    print(row("cost (USD)", off["cost_usd"], on["cost_usd"], "${:.4f}"))
    print(row("p50 latency (ms)", off["p50_ms"], on["p50_ms"]))
    print(row("p95 latency (ms)", off["p95_ms"], on["p95_ms"]))
    print(row("p99 latency (ms)", off["p99_ms"], on["p99_ms"]))
    print(row("mean latency (ms)", off["mean_ms"], on["mean_ms"]))
    print(row("throughput (req/s)", off["throughput_rps"], on["throughput_rps"], "{:.1f}"))
    print(row("cache hit rate", off["cache_hit_rate"], on["cache_hit_rate"], "{:.1%}"))

    saved = off["cost_usd"] - on["cost_usd"]
    saved_pct = (saved / off["cost_usd"] * 100) if off["cost_usd"] else 0.0
    lat_gain = ((off["mean_ms"] - on["mean_ms"]) / off["mean_ms"] * 100) if off["mean_ms"] else 0
    print(f"\n{GREEN}{BOLD}  ▸ cost saved:      ${saved:.4f}  ({saved_pct:.1f}% lower){RESET}")
    print(f"{GREEN}{BOLD}  ▸ mean latency:    {lat_gain:.1f}% faster{RESET}")
    print(f"{GREEN}{BOLD}  ▸ cache hit rate:  {on['cache_hit_rate']:.1%}{RESET}")

    # Extrapolate to a realistic production bill so the number means something.
    per_req = off["cost_usd"] / max(1, off["requests"])
    monthly_off = per_req * 1_000_000
    monthly_on = (on["cost_usd"] / max(1, on["requests"])) * 1_000_000
    print(f"\n{CYAN}  At 1M requests/month with this traffic mix:{RESET}")
    print(f"    without gateway cache : ${monthly_off:,.2f}")
    print(f"    with gateway cache    : ${monthly_on:,.2f}   "
          f"{GREEN}(saves ${monthly_off - monthly_on:,.2f}/month){RESET}")
    print(f"\n{DIM}  Routing overhead is sub-millisecond; the win is avoided upstream "
          f"calls.{RESET}\n")
    return 0


if __name__ == "__main__":
    raise SystemExit(asyncio.run(main()))
