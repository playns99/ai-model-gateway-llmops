"""Budget enforcement + rate limiting."""

from gateway.config import Budget
from gateway.governance import BudgetManager, RateLimiter
from gateway.store import UsageRecord


def _spend(store, team, cost):
    store.record(UsageRecord(request_id="r", team=team, virtual_model="good",
                             provider="mock", upstream_model="mock-good",
                             cost_usd=cost))


def test_unlimited_budget_always_allowed(budgets):
    status = budgets.check("anyone", Budget(monthly_usd=0))
    assert status.allowed is True
    assert status.remaining_usd == float("inf")


def test_under_budget_allowed(budgets, store):
    _spend(store, "t", 1.0)
    status = budgets.check("t", Budget(monthly_usd=10))
    assert status.allowed is True
    assert status.spent_usd == 1.0
    assert status.remaining_usd == 9.0
    assert status.used_pct == 10.0


def test_over_hard_budget_blocked(budgets, store):
    _spend(store, "t", 12.0)
    status = budgets.check("t", Budget(monthly_usd=10, hard_limit=True))
    assert status.allowed is False
    assert "budget" in status.reason


def test_over_soft_budget_allowed_but_flagged(budgets, store):
    _spend(store, "t", 12.0)
    status = budgets.check("t", Budget(monthly_usd=10, hard_limit=False))
    assert status.allowed is True          # warn-only
    assert status.reason is not None       # but still reported


def test_spend_accumulates(budgets, store):
    _spend(store, "t", 1.5)
    _spend(store, "t", 2.5)
    assert budgets.spend("t") == 4.0


def test_optimistic_add_updates_spend(store):
    mgr = BudgetManager(store, cache_ttl=60)
    assert mgr.spend("t") == 0.0
    mgr.add("t", 3.0)
    assert mgr.spend("t") == 3.0           # served from cache, no DB round-trip


def test_teams_are_isolated(budgets, store):
    _spend(store, "a", 5.0)
    assert budgets.spend("a") == 5.0
    assert budgets.spend("b") == 0.0


# ---------------- rate limiter ----------------
def test_rate_limiter_allows_then_blocks(limiter):
    assert limiter.allow("k")[0] is True
    assert limiter.allow("k")[0] is True
    allowed, remaining = limiter.allow("k")        # 3rd in a 2/min window
    assert allowed is False and remaining == 0


def test_rate_limiter_is_per_key(limiter):
    limiter.allow("a"); limiter.allow("a")
    assert limiter.allow("a")[0] is False
    assert limiter.allow("b")[0] is True           # different key unaffected


def test_rate_limiter_disabled_never_blocks():
    rl = RateLimiter(requests_per_minute=1, enabled=False)
    for _ in range(10):
        assert rl.allow("k")[0] is True


def test_rate_limiter_reset(limiter):
    limiter.allow("k"); limiter.allow("k")
    assert limiter.allow("k")[0] is False
    limiter.reset()
    assert limiter.allow("k")[0] is True
