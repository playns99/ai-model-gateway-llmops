"""End-to-end API tests through the real FastAPI app (mock provider, temp DB)."""

from tests.conftest import chat_body


# ---------------- auth ----------------
def test_requires_api_key(client):
    r = client.post("/v1/chat/completions", json=chat_body())
    assert r.status_code == 401
    assert r.json()["error"]["type"] == "authentication_error"


def test_rejects_unknown_api_key(client):
    r = client.post("/v1/chat/completions", json=chat_body(),
                    headers={"Authorization": "Bearer nope"})
    assert r.status_code == 401


# ---------------- chat ----------------
def test_chat_completion_openai_shape(client):
    r = client.post("/v1/chat/completions", json=chat_body(),
                    headers={"Authorization": "Bearer k-test"})
    assert r.status_code == 200
    body = r.json()
    # OpenAI-compatible surface
    assert body["object"] == "chat.completion"
    assert body["choices"][0]["message"]["role"] == "assistant"
    assert body["usage"]["total_tokens"] > 0
    # gateway telemetry
    gw = body["gateway"]
    assert gw["provider"] == "mock"
    assert gw["team"] == "testers"
    assert gw["cached"] is False
    assert gw["cost_usd"] >= 0


def test_fallback_visible_in_response(client):
    r = client.post("/v1/chat/completions", json=chat_body("fallback"),
                    headers={"Authorization": "Bearer k-test"})
    assert r.status_code == 200
    gw = r.json()["gateway"]
    assert gw["fallback_used"] is True
    assert gw["attempts"] == ["mock/mock-fail", "mock/mock-good"]


def test_cache_hit_on_second_identical_request(client):
    h = {"Authorization": "Bearer k-test"}
    first = client.post("/v1/chat/completions", json=chat_body(), headers=h).json()
    second = client.post("/v1/chat/completions", json=chat_body(), headers=h).json()
    assert first["gateway"]["cached"] is False
    assert second["gateway"]["cached"] is True
    assert second["gateway"]["cost_usd"] == 0.0


def test_unknown_model_returns_400(client):
    r = client.post("/v1/chat/completions", json=chat_body("nope"),
                    headers={"Authorization": "Bearer k-test"})
    assert r.status_code == 400
    assert r.json()["error"]["type"] == "invalid_request_error"


def test_all_upstreams_failed_returns_502(client):
    r = client.post("/v1/chat/completions", json=chat_body("allfail"),
                    headers={"Authorization": "Bearer k-test"})
    assert r.status_code == 502
    assert r.json()["error"]["type"] == "upstream_error"


def test_streaming_not_supported_yet(client):
    body = chat_body() | {"stream": True}
    r = client.post("/v1/chat/completions", json=body,
                    headers={"Authorization": "Bearer k-test"})
    assert r.status_code == 400


# ---------------- governance ----------------
def test_hard_budget_blocks_with_402(client):
    h = {"Authorization": "Bearer k-poor"}
    first = client.post("/v1/chat/completions", json=chat_body(), headers=h)
    assert first.status_code == 200                     # tiny budget not yet spent
    second = client.post("/v1/chat/completions", json=chat_body("good", "different"),
                         headers=h)
    assert second.status_code == 402
    assert second.json()["error"]["type"] == "budget_exceeded"


def test_soft_budget_does_not_block(client):
    h = {"Authorization": "Bearer k-soft"}
    client.post("/v1/chat/completions", json=chat_body(), headers=h)
    again = client.post("/v1/chat/completions", json=chat_body("good", "another"),
                        headers=h)
    assert again.status_code == 200                     # warn-only budget


def test_rate_limit_returns_429(client):
    gw = client.app.state.gw
    gw.limiter.enabled = True
    gw.limiter.rpm = 2
    gw.limiter.reset()
    h = {"Authorization": "Bearer k-test"}
    for i in range(2):
        assert client.post("/v1/chat/completions",
                           json=chat_body("good", f"msg{i}"), headers=h).status_code == 200
    blocked = client.post("/v1/chat/completions", json=chat_body("good", "msg3"), headers=h)
    assert blocked.status_code == 429
    assert blocked.json()["error"]["type"] == "rate_limit_error"
    gw.limiter.enabled = False


# ---------------- discovery / ops ----------------
def test_list_models(client):
    r = client.get("/v1/models")
    assert r.status_code == 200
    ids = [m["id"] for m in r.json()["data"]]
    assert "good" in ids and "fallback" in ids


def test_healthz(client):
    r = client.get("/healthz")
    assert r.status_code == 200
    body = r.json()
    assert body["status"] == "ok"
    assert "mock" in body["providers"]


def test_metrics_endpoint(client):
    client.post("/v1/chat/completions", json=chat_body(),
                headers={"Authorization": "Bearer k-test"})
    r = client.get("/metrics")
    assert r.status_code == 200
    assert "gateway_requests_total" in r.text


# ---------------- admin ----------------
def test_admin_usage_summary(client):
    h = {"Authorization": "Bearer k-test"}
    client.post("/v1/chat/completions", json=chat_body(), headers=h)
    r = client.get("/admin/usage", headers=h)
    assert r.status_code == 200
    body = r.json()
    assert body["requests"] >= 1
    assert body["total_tokens"] > 0


def test_admin_budgets(client):
    r = client.get("/admin/budgets", headers={"Authorization": "Bearer k-test"})
    assert r.status_code == 200
    teams = {b["team"] for b in r.json()["budgets"]}
    assert {"testers", "poor", "soft"} <= teams


def test_admin_cache_stats_and_clear(client):
    h = {"Authorization": "Bearer k-test"}
    client.post("/v1/chat/completions", json=chat_body(), headers=h)
    client.post("/v1/chat/completions", json=chat_body(), headers=h)   # hit
    stats = client.get("/admin/cache", headers=h).json()
    assert stats["hits"] >= 1
    assert client.delete("/admin/cache", headers=h).json()["cleared"] is True
    assert client.get("/admin/cache", headers=h).json()["entries"] == 0


def test_admin_requires_auth(client):
    assert client.get("/admin/usage").status_code == 401
