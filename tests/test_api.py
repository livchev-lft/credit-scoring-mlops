import pytest
from conftest import make_client


@pytest.fixture
def client(monkeypatch):
    with make_client(monkeypatch, CHALLENGER_MODE="off") as c:
        yield c


def test_health(client):
    assert client.get("/health/live").json() == {"status": "alive"}
    r = client.get("/health/ready")
    assert r.status_code == 200 and r.json()["status"] == "ready"


def test_predict_ok(client, sample):
    r = client.post("/v1/predict", json={"client_id": "c-1", "features": sample})
    assert r.status_code == 200, r.text
    body = r.json()
    assert 0.0 <= body["probability"] <= 1.0
    assert body["decision"] in ("approve", "reject")
    assert body["variant"] == "champion"
    assert body["risk_band"] in ("low", "medium", "high")


def test_predict_deterministic(client, sample):
    p1 = client.post("/v1/predict", json={"features": sample}).json()["probability"]
    p2 = client.post("/v1/predict", json={"features": sample}).json()["probability"]
    assert p1 == p2


def test_missing_feature_422(client, sample):
    sample.pop("AGE")
    assert client.post("/v1/predict", json={"features": sample}).status_code == 422


def test_out_of_range_422(client, sample):
    sample["AGE"] = 250
    assert client.post("/v1/predict", json={"features": sample}).status_code == 422


def test_extra_field_422(client, sample):
    sample["UNKNOWN"] = 1
    assert client.post("/v1/predict", json={"features": sample}).status_code == 422


def test_batch(client, sample):
    r = client.post("/v1/predict/batch", json={"items": [{"features": sample}] * 5})
    assert r.status_code == 200 and len(r.json()) == 5


def test_metrics_exposed(client, sample):
    client.post("/v1/predict", json={"features": sample})
    text = client.get("/metrics").text
    assert "model_predictions_total" in text
    assert "http_request_duration_seconds" in text
    assert "model_input_feature_value" in text


def test_model_info(client):
    info = client.get("/v1/model").json()
    assert info["champion"]["threshold"] > 0
    assert len(info["features"]) == 23


def test_ab_routing_sticky(monkeypatch, sample):
    with make_client(monkeypatch, CHALLENGER_MODE="ab", CHALLENGER_MODEL="credit_nn_pruned.onnx",
                     AB_WEIGHT="0.5") as c:
        variants = {c.post("/v1/predict", json={"client_id": f"client-{i}", "features": sample}).json()["variant"]
                    for i in range(40)}
        assert variants == {"champion", "challenger"}
        first = c.post("/v1/predict", json={"client_id": "sticky", "features": sample}).json()["variant"]
        for _ in range(5):
            assert c.post("/v1/predict", json={"client_id": "sticky", "features": sample}).json()["variant"] == first


def test_shadow_mode_returns_champion(monkeypatch, sample):
    with make_client(monkeypatch, CHALLENGER_MODE="shadow", CHALLENGER_MODEL="credit_nn_pruned.onnx") as c:
        body = c.post("/v1/predict", json={"features": sample}).json()
        assert body["variant"] == "champion"
        assert "shadow_score_abs_diff" in c.get("/metrics").text


def test_api_key(monkeypatch, sample):
    with make_client(monkeypatch, API_KEY="secret", CHALLENGER_MODE="off") as c:
        assert c.post("/v1/predict", json={"features": sample}).status_code == 401
        ok = c.post("/v1/predict", json={"features": sample}, headers={"X-API-Key": "secret"})
        assert ok.status_code == 200
