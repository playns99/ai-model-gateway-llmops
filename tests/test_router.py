"""Router behaviour: routing, fallback, caching, cost metering, usage ledger."""

import pytest

from gateway.router import NoTargetAvailable
from gateway.schemas import ChatRequest, Message


def req(model="good", text="hello world"):
    return ChatRequest(model=model, messages=[Message(role="user", content=text)])


async def test_successful_route(router):
    outcome = await router.route(req(), team="testers")
    meta = outcome.response.gateway
    assert meta.provider == "mock"
    assert meta.upstream_model == "mock-good"
    assert meta.fallback_used is False
    assert meta.cached is False
    assert meta.attempts == ["mock/mock-good"]
    assert outcome.response.choices[0].message.content.startswith("[mock-good]")


async def test_fallback_on_retryable_failure(router):
    outcome = await router.route(req("fallback"), team="testers")
    meta = outcome.response.gateway
    assert meta.fallback_used is True
    assert meta.upstream_model == "mock-good"          # second target served it
    assert meta.attempts == ["mock/mock-fail", "mock/mock-good"]


async def test_no_fallback_on_non_retryable_failure(router):
    """A 400-class upstream error is our fault — trying another provider is wrong."""
    with pytest.raises(NoTargetAvailable) as exc:
        await router.route(req("badrequest"), team="testers")
    assert exc.value.attempts == ["mock/mock-badrequest"]   # stopped, did not fall back


async def test_all_targets_failed(router):
    with pytest.raises(NoTargetAvailable):
        await router.route(req("allfail"), team="testers")


async def test_unknown_provider_is_skipped(router):
    with pytest.raises(NoTargetAvailable) as exc:
        await router.route(req("missingprovider"), team="testers")
    assert "unknown provider" in " ".join(exc.value.errors)


async def test_cache_hit_on_repeat(router):
    first = await router.route(req(), team="testers")
    second = await router.route(req(), team="testers")
    assert first.response.gateway.cached is False
    assert second.response.gateway.cached is True
    assert second.response.gateway.cost_usd == 0.0        # cached = free
    assert (second.response.choices[0].message.content
            == first.response.choices[0].message.content)


async def test_cache_miss_for_different_prompt(router):
    await router.route(req(text="one"), team="testers")
    other = await router.route(req(text="two"), team="testers")
    assert other.response.gateway.cached is False


async def test_cost_is_metered(router, config):
    outcome = await router.route(req(), team="testers")
    usage = outcome.response.usage
    expected = config.price_for("mock-good").cost_usd(
        usage.prompt_tokens, usage.completion_tokens)
    assert outcome.response.gateway.cost_usd == pytest.approx(round(expected, 6))
    assert usage.total_tokens == usage.prompt_tokens + usage.completion_tokens


async def test_usage_is_recorded_in_ledger(router, store):
    await router.route(req(), team="testers")
    summary = store.summary()
    assert summary["requests"] == 1
    assert summary["by_team"][0]["team"] == "testers"
    assert summary["total_tokens"] > 0


async def test_cached_request_recorded_as_cache_hit(router, store):
    await router.route(req(), team="testers")
    await router.route(req(), team="testers")
    summary = store.summary()
    assert summary["requests"] == 2
    assert summary["cache_hits"] == 1
    assert summary["cache_hit_rate"] == 0.5


async def test_failed_route_recorded_as_error(router, store):
    with pytest.raises(NoTargetAvailable):
        await router.route(req("allfail"), team="testers")
    assert store.recent(1)[0]["status"] == "error"
