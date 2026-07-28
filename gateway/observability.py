"""Prometheus metrics + structured logging.

SRE-grade observability is the differentiator here: this gateway does not just
proxy tokens, it tells you latency percentiles, error rates, fallback rates,
cache hit rate and *cost* — per team, per model, per provider — so you can put
real SLOs on an LLM platform.
"""

from __future__ import annotations

import json
import logging
import sys
import time
from typing import Any

try:  # prometheus_client is optional; the gateway still runs without it
    from prometheus_client import (CONTENT_TYPE_LATEST, Counter, Gauge,  # type: ignore
                                   Histogram, generate_latest)
    PROMETHEUS_AVAILABLE = True
except Exception:  # pragma: no cover - exercised only when dep is absent
    PROMETHEUS_AVAILABLE = False
    CONTENT_TYPE_LATEST = "text/plain; version=0.0.4; charset=utf-8"

    class _Noop:
        def labels(self, *a: Any, **k: Any) -> "_Noop": return self
        def inc(self, *a: Any, **k: Any) -> None: return None
        def observe(self, *a: Any, **k: Any) -> None: return None
        def set(self, *a: Any, **k: Any) -> None: return None

    def Counter(*a: Any, **k: Any) -> _Noop: return _Noop()      # type: ignore
    def Histogram(*a: Any, **k: Any) -> _Noop: return _Noop()    # type: ignore
    def Gauge(*a: Any, **k: Any) -> _Noop: return _Noop()        # type: ignore
    def generate_latest() -> bytes:                              # type: ignore
        return b"# prometheus_client not installed\n"


REQUESTS = Counter(
    "gateway_requests_total", "Chat completion requests served",
    ["team", "virtual_model", "provider", "status"])
LATENCY = Histogram(
    "gateway_request_latency_seconds", "End-to-end gateway latency",
    ["virtual_model", "provider"],
    buckets=(0.01, 0.05, 0.1, 0.25, 0.5, 1, 2, 5, 10, 30, 60))
TOKENS = Counter(
    "gateway_tokens_total", "Tokens processed", ["provider", "kind"])
COST = Counter(
    "gateway_cost_usd_total", "Cost in USD", ["team", "provider"])
CACHE_HITS = Counter("gateway_cache_hits_total", "Cache hits")
CACHE_MISSES = Counter("gateway_cache_misses_total", "Cache misses")
FALLBACKS = Counter(
    "gateway_fallbacks_total", "Requests served by a fallback target", ["virtual_model"])
UPSTREAM_ERRORS = Counter(
    "gateway_upstream_errors_total", "Upstream provider errors", ["provider", "retryable"])
BUDGET_REJECTIONS = Counter(
    "gateway_budget_rejections_total", "Requests rejected over budget", ["team"])
RATE_LIMITED = Counter("gateway_rate_limited_total", "Requests rate limited", ["team"])
BUDGET_USED = Gauge("gateway_budget_used_ratio", "Month-to-date budget used (0-1)", ["team"])


def metrics_payload() -> tuple[bytes, str]:
    return generate_latest(), CONTENT_TYPE_LATEST


# ---------------------------------------------------------------- logging
class JsonFormatter(logging.Formatter):
    """One JSON object per line — ready for Splunk/ELK/Log Analytics."""

    def format(self, record: logging.LogRecord) -> str:
        payload: dict[str, Any] = {
            "ts": time.strftime("%Y-%m-%dT%H:%M:%S", time.gmtime(record.created)),
            "level": record.levelname,
            "logger": record.name,
            "msg": record.getMessage(),
        }
        for key, value in getattr(record, "extra_fields", {}).items():
            payload[key] = value
        if record.exc_info:
            payload["exc"] = self.formatException(record.exc_info)
        return json.dumps(payload, default=str)


def get_logger(name: str = "gateway") -> logging.Logger:
    logger = logging.getLogger(name)
    if not logger.handlers:
        handler = logging.StreamHandler(sys.stdout)
        handler.setFormatter(JsonFormatter())
        logger.addHandler(handler)
        logger.setLevel(logging.INFO)
        logger.propagate = False
    return logger


def log_event(logger: logging.Logger, msg: str, **fields: Any) -> None:
    logger.info(msg, extra={"extra_fields": fields})
