"""Declarative gateway configuration.

Everything the gateway does — which models exist, where they route, what they
cost, who can call them, and what budget they have — is data, not code. Edit
`config/gateway.yaml`; no code change required to add a model or a team.
"""

from __future__ import annotations

import os
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import yaml

DEFAULT_CONFIG_PATH = Path(os.environ.get("GATEWAY_CONFIG", "config/gateway.yaml"))


class ConfigError(Exception):
    """Raised when the gateway configuration is invalid."""


@dataclass(frozen=True)
class Target:
    """One concrete provider+model a virtual route can dispatch to."""

    provider: str
    model: str

    def __str__(self) -> str:  # nice logs: "anthropic/claude-opus-4-8"
        return f"{self.provider}/{self.model}"


@dataclass(frozen=True)
class Price:
    """USD per 1M tokens."""

    input: float = 0.0
    output: float = 0.0

    def cost_usd(self, prompt_tokens: int, completion_tokens: int) -> float:
        return (prompt_tokens * self.input + completion_tokens * self.output) / 1_000_000


@dataclass
class CacheConfig:
    enabled: bool = True
    ttl_seconds: int = 900
    max_entries: int = 5_000


@dataclass
class RateLimitConfig:
    enabled: bool = True
    requests_per_minute: int = 120


@dataclass
class Budget:
    monthly_usd: float = 0.0        # 0 == unlimited
    hard_limit: bool = True          # True: reject over budget; False: warn only


@dataclass
class ApiKey:
    key: str
    team: str


@dataclass
class Config:
    routes: dict[str, list[Target]] = field(default_factory=dict)
    pricing: dict[str, Price] = field(default_factory=dict)
    cache: CacheConfig = field(default_factory=CacheConfig)
    rate_limit: RateLimitConfig = field(default_factory=RateLimitConfig)
    budgets: dict[str, Budget] = field(default_factory=dict)   # team -> Budget
    default_budget: Budget = field(default_factory=Budget)
    keys: dict[str, ApiKey] = field(default_factory=dict)      # key -> ApiKey
    auth_required: bool = True

    # ---- lookups -------------------------------------------------------
    def targets_for(self, model: str) -> list[Target]:
        """Resolve a virtual model name to its ordered fallback chain.

        Unknown names are passed through as `provider/model` if they contain a
        slash, so clients can address a provider directly without config.
        """
        if model in self.routes:
            return self.routes[model]
        if "/" in model:
            provider, _, upstream = model.partition("/")
            return [Target(provider=provider, model=upstream)]
        raise ConfigError(
            f"Unknown model {model!r}. Known routes: {sorted(self.routes)}"
        )

    def price_for(self, model: str) -> Price:
        return self.pricing.get(model, Price())

    def budget_for(self, team: str) -> Budget:
        return self.budgets.get(team, self.default_budget)

    def team_for_key(self, key: str | None) -> str | None:
        if not self.auth_required:
            return self.keys[key].team if key and key in self.keys else "public"
        if not key:
            return None
        entry = self.keys.get(key)
        return entry.team if entry else None


def _expand_env(value: Any) -> Any:
    """Expand ${VAR} references so secrets live in the environment, not YAML."""
    if isinstance(value, str):
        return os.path.expandvars(value)
    if isinstance(value, dict):
        return {k: _expand_env(v) for k, v in value.items()}
    if isinstance(value, list):
        return [_expand_env(v) for v in value]
    return value


def load_config(path: str | Path | None = None) -> Config:
    path = Path(path or DEFAULT_CONFIG_PATH)
    if not path.exists():
        raise ConfigError(f"Config file not found: {path}")
    raw = _expand_env(yaml.safe_load(path.read_text()) or {})

    routes: dict[str, list[Target]] = {}
    for name, targets in (raw.get("routes") or {}).items():
        if not targets:
            raise ConfigError(f"Route {name!r} has no targets")
        chain = []
        for t in targets:
            if not t.get("provider") or not t.get("model"):
                raise ConfigError(f"Route {name!r}: each target needs 'provider' and 'model'")
            chain.append(Target(provider=t["provider"], model=t["model"]))
        routes[name] = chain

    pricing = {
        model: Price(input=float(p.get("input", 0)), output=float(p.get("output", 0)))
        for model, p in (raw.get("pricing") or {}).items()
    }

    cache_raw = raw.get("cache") or {}
    cache = CacheConfig(
        enabled=bool(cache_raw.get("enabled", True)),
        ttl_seconds=int(cache_raw.get("ttl_seconds", 900)),
        max_entries=int(cache_raw.get("max_entries", 5000)),
    )

    rl_raw = raw.get("rate_limit") or {}
    rate_limit = RateLimitConfig(
        enabled=bool(rl_raw.get("enabled", True)),
        requests_per_minute=int(rl_raw.get("requests_per_minute", 120)),
    )

    budgets_raw = raw.get("budgets") or {}
    default_budget = Budget(
        monthly_usd=float((budgets_raw.get("default") or {}).get("monthly_usd", 0) or 0),
        hard_limit=bool((budgets_raw.get("default") or {}).get("hard_limit", True)),
    )
    budgets = {
        team: Budget(
            monthly_usd=float(b.get("monthly_usd", 0) or 0),
            hard_limit=bool(b.get("hard_limit", True)),
        )
        for team, b in (budgets_raw.get("teams") or {}).items()
    }

    keys = {
        k["key"]: ApiKey(key=k["key"], team=k.get("team", "default"))
        for k in (raw.get("keys") or [])
        if k.get("key")
    }

    return Config(
        routes=routes,
        pricing=pricing,
        cache=cache,
        rate_limit=rate_limit,
        budgets=budgets,
        default_budget=default_budget,
        keys=keys,
        auth_required=bool(raw.get("auth_required", True)),
    )
