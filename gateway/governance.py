"""Cost governance + rate limiting.

This is the piece most gateways skip and every finance team asks for: a hard,
per-team monthly budget enforced *before* the spend happens, plus a simple
sliding-window rate limiter.
"""

from __future__ import annotations

import threading
import time
from collections import defaultdict, deque
from dataclasses import dataclass

from .config import Budget
from .store import UsageStore


@dataclass
class BudgetStatus:
    team: str
    spent_usd: float
    limit_usd: float          # 0 == unlimited
    allowed: bool
    reason: str | None = None

    @property
    def remaining_usd(self) -> float:
        return max(0.0, self.limit_usd - self.spent_usd) if self.limit_usd else float("inf")

    @property
    def used_pct(self) -> float:
        return round(100 * self.spent_usd / self.limit_usd, 2) if self.limit_usd else 0.0


class BudgetManager:
    """Checks a team's month-to-date spend against its configured budget.

    Spend is read from the usage ledger and cached briefly so a hot path does
    not hit SQLite on every request.
    """

    def __init__(self, store: UsageStore, *, cache_ttl: float = 5.0):
        self.store = store
        self.cache_ttl = cache_ttl
        self._spend: dict[str, tuple[float, float]] = {}   # team -> (spend, fetched_at)
        self._lock = threading.Lock()

    def spend(self, team: str) -> float:
        now = time.time()
        with self._lock:
            cached = self._spend.get(team)
            if cached and (now - cached[1]) < self.cache_ttl:
                return cached[0]
        value = self.store.month_spend(team)
        with self._lock:
            self._spend[team] = (value, now)
        return value

    def add(self, team: str, cost_usd: float) -> None:
        """Optimistically account for a just-served request."""
        with self._lock:
            spent, at = self._spend.get(team, (self.store.month_spend(team), time.time()))
            self._spend[team] = (spent + cost_usd, at)

    def check(self, team: str, budget: Budget) -> BudgetStatus:
        spent = self.spend(team)
        limit = budget.monthly_usd
        if not limit:
            return BudgetStatus(team=team, spent_usd=spent, limit_usd=0.0, allowed=True)
        over = spent >= limit
        allowed = not (over and budget.hard_limit)
        reason = None
        if over:
            reason = (f"team '{team}' has used ${spent:,.6f} of its ${limit:,.6f} "
                      f"monthly budget")
        return BudgetStatus(team=team, spent_usd=spent, limit_usd=limit,
                            allowed=allowed, reason=reason)

    def invalidate(self, team: str | None = None) -> None:
        with self._lock:
            self._spend.pop(team, None) if team else self._spend.clear()


class RateLimiter:
    """Sliding-window limiter keyed by API key (or team)."""

    def __init__(self, *, requests_per_minute: int = 120, enabled: bool = True):
        self.rpm = requests_per_minute
        self.enabled = enabled
        self._hits: dict[str, deque[float]] = defaultdict(deque)
        self._lock = threading.Lock()

    def allow(self, key: str) -> tuple[bool, int]:
        """Returns (allowed, remaining)."""
        if not self.enabled or self.rpm <= 0:
            return True, self.rpm
        now = time.time()
        window_start = now - 60.0
        with self._lock:
            q = self._hits[key]
            while q and q[0] < window_start:
                q.popleft()
            if len(q) >= self.rpm:
                return False, 0
            q.append(now)
            return True, self.rpm - len(q)

    def reset(self) -> None:
        with self._lock:
            self._hits.clear()
