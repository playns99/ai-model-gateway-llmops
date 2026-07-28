import pytest

from gateway.config import ConfigError, Price


def test_routes_loaded(config):
    assert "good" in config.routes
    assert str(config.routes["fallback"][0]) == "mock/mock-fail"
    assert str(config.routes["fallback"][1]) == "mock/mock-good"


def test_targets_for_known_route(config):
    targets = config.targets_for("fallback")
    assert [t.model for t in targets] == ["mock-fail", "mock-good"]


def test_targets_for_direct_provider_syntax(config):
    """Clients can bypass routes with 'provider/model'."""
    targets = config.targets_for("mock/mock-good")
    assert len(targets) == 1
    assert targets[0].provider == "mock"
    assert targets[0].model == "mock-good"


def test_targets_for_unknown_model_raises(config):
    with pytest.raises(ConfigError):
        config.targets_for("does-not-exist")


def test_pricing_lookup_and_cost(config):
    price = config.price_for("mock-good")
    assert price.input == 1.0 and price.output == 2.0
    # 1M prompt + 1M completion = $1 + $2
    assert price.cost_usd(1_000_000, 1_000_000) == pytest.approx(3.0)


def test_unknown_model_is_free(config):
    assert config.price_for("nope").cost_usd(1000, 1000) == 0.0


def test_budget_lookup(config):
    assert config.budget_for("poor").monthly_usd == pytest.approx(0.0000001)
    assert config.budget_for("poor").hard_limit is True
    assert config.budget_for("soft").hard_limit is False
    assert config.budget_for("unknown-team").monthly_usd == 0  # default = unlimited


def test_team_for_key(config):
    assert config.team_for_key("k-test") == "testers"
    assert config.team_for_key("bogus") is None
    assert config.team_for_key(None) is None


def test_price_zero_default():
    assert Price().cost_usd(10_000, 10_000) == 0.0
