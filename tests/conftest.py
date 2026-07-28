"""Shared fixtures — everything runs against the mock provider, no API keys."""

from __future__ import annotations

from pathlib import Path

import pytest

from gateway.cache import ResponseCache
from gateway.config import load_config
from gateway.governance import BudgetManager, RateLimiter
from gateway.providers.mock import MockProvider
from gateway.router import Router
from gateway.store import UsageStore

CONFIG_PATH = Path(__file__).parent / "fixtures" / "test_gateway.yaml"


@pytest.fixture
def config():
    return load_config(CONFIG_PATH)


@pytest.fixture
def store(tmp_path):
    s = UsageStore(str(tmp_path / "usage.db"))
    yield s
    s.close()


@pytest.fixture
def cache(config):
    return ResponseCache(ttl_seconds=config.cache.ttl_seconds,
                         max_entries=config.cache.max_entries,
                         enabled=config.cache.enabled)


@pytest.fixture
def providers():
    return {"mock": MockProvider(latency_ms=1)}


@pytest.fixture
def router(config, providers, cache, store):
    return Router(config=config, providers=providers, cache=cache, store=store)


@pytest.fixture
def budgets(store):
    return BudgetManager(store, cache_ttl=0.0)   # no caching in tests


@pytest.fixture
def limiter():
    return RateLimiter(requests_per_minute=2, enabled=True)


@pytest.fixture
def client(tmp_path):
    """FastAPI TestClient wired to the test config + mock provider + temp DB."""
    from fastapi.testclient import TestClient

    from gateway.main import create_app

    app = create_app(config_path=CONFIG_PATH,
                     db_path=str(tmp_path / "api.db"),
                     providers={"mock": MockProvider(latency_ms=1)})
    with TestClient(app) as c:
        yield c


def chat_body(model: str = "good", text: str = "hello world") -> dict:
    return {"model": model, "messages": [{"role": "user", "content": text}]}
