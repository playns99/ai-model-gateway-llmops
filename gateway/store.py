"""Usage ledger — every request is recorded so cost is auditable.

SQLite by default (zero setup, works in the container and on a laptop). The
interface is intentionally narrow so swapping in Postgres later is a small,
contained change.
"""

from __future__ import annotations

import os
import sqlite3
import threading
import time
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path

DEFAULT_DB = os.environ.get("GATEWAY_DB", "data/usage.db")

SCHEMA = """
CREATE TABLE IF NOT EXISTS usage (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    ts REAL NOT NULL,
    month TEXT NOT NULL,
    request_id TEXT NOT NULL,
    team TEXT NOT NULL,
    virtual_model TEXT NOT NULL,
    provider TEXT NOT NULL,
    upstream_model TEXT NOT NULL,
    prompt_tokens INTEGER NOT NULL DEFAULT 0,
    completion_tokens INTEGER NOT NULL DEFAULT 0,
    cost_usd REAL NOT NULL DEFAULT 0,
    latency_ms REAL NOT NULL DEFAULT 0,
    cached INTEGER NOT NULL DEFAULT 0,
    fallback_used INTEGER NOT NULL DEFAULT 0,
    status TEXT NOT NULL DEFAULT 'ok'
);
CREATE INDEX IF NOT EXISTS idx_usage_team_month ON usage(team, month);
CREATE INDEX IF NOT EXISTS idx_usage_ts ON usage(ts);
"""


def current_month() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m")


@dataclass
class UsageRecord:
    request_id: str
    team: str
    virtual_model: str
    provider: str
    upstream_model: str
    prompt_tokens: int = 0
    completion_tokens: int = 0
    cost_usd: float = 0.0
    latency_ms: float = 0.0
    cached: bool = False
    fallback_used: bool = False
    status: str = "ok"


class UsageStore:
    def __init__(self, path: str | Path = DEFAULT_DB):
        self.path = str(path)
        if self.path != ":memory:":
            Path(self.path).parent.mkdir(parents=True, exist_ok=True)
        self._lock = threading.Lock()
        # check_same_thread=False: FastAPI serves requests on a threadpool;
        # all writes are serialised through self._lock.
        self._conn = sqlite3.connect(self.path, check_same_thread=False)
        self._conn.row_factory = sqlite3.Row
        with self._lock:
            self._conn.executescript(SCHEMA)
            self._conn.commit()

    def record(self, rec: UsageRecord) -> None:
        with self._lock:
            self._conn.execute(
                """INSERT INTO usage (ts, month, request_id, team, virtual_model, provider,
                       upstream_model, prompt_tokens, completion_tokens, cost_usd,
                       latency_ms, cached, fallback_used, status)
                   VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?)""",
                (time.time(), current_month(), rec.request_id, rec.team, rec.virtual_model,
                 rec.provider, rec.upstream_model, rec.prompt_tokens, rec.completion_tokens,
                 rec.cost_usd, rec.latency_ms, int(rec.cached), int(rec.fallback_used),
                 rec.status),
            )
            self._conn.commit()

    def month_spend(self, team: str, month: str | None = None) -> float:
        month = month or current_month()
        with self._lock:
            row = self._conn.execute(
                "SELECT COALESCE(SUM(cost_usd), 0) AS s FROM usage WHERE team=? AND month=?",
                (team, month),
            ).fetchone()
        return float(row["s"] or 0.0)

    def summary(self, month: str | None = None) -> dict:
        month = month or current_month()
        with self._lock:
            totals = self._conn.execute(
                """SELECT COUNT(*) n, COALESCE(SUM(cost_usd),0) cost,
                          COALESCE(SUM(prompt_tokens+completion_tokens),0) tokens,
                          COALESCE(AVG(latency_ms),0) avg_latency,
                          COALESCE(SUM(cached),0) cached,
                          COALESCE(SUM(fallback_used),0) fallbacks
                   FROM usage WHERE month=?""", (month,)).fetchone()
            by_team = self._conn.execute(
                """SELECT team, COUNT(*) n, COALESCE(SUM(cost_usd),0) cost
                   FROM usage WHERE month=? GROUP BY team ORDER BY cost DESC""",
                (month,)).fetchall()
            by_model = self._conn.execute(
                """SELECT virtual_model, provider, COUNT(*) n,
                          COALESCE(SUM(cost_usd),0) cost
                   FROM usage WHERE month=? GROUP BY virtual_model, provider
                   ORDER BY cost DESC""", (month,)).fetchall()
        n = int(totals["n"] or 0)
        return {
            "month": month,
            "requests": n,
            "total_cost_usd": round(float(totals["cost"] or 0), 6),
            "total_tokens": int(totals["tokens"] or 0),
            "avg_latency_ms": round(float(totals["avg_latency"] or 0), 2),
            "cache_hits": int(totals["cached"] or 0),
            "cache_hit_rate": round(int(totals["cached"] or 0) / n, 4) if n else 0.0,
            "fallbacks": int(totals["fallbacks"] or 0),
            "by_team": [dict(r) for r in by_team],
            "by_model": [dict(r) for r in by_model],
        }

    def recent(self, limit: int = 50) -> list[dict]:
        with self._lock:
            rows = self._conn.execute(
                "SELECT * FROM usage ORDER BY ts DESC LIMIT ?", (limit,)).fetchall()
        return [dict(r) for r in rows]

    def close(self) -> None:
        with self._lock:
            self._conn.close()
