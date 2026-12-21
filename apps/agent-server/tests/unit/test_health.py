#//- kiểm thử endpoint GET /health không cần api key và không lộ thông tin hạ tầng
from fastapi.testclient import TestClient

from app.main import app


def test_health_returns_ok_without_leaking_infra() -> None:
    #//- kiểm tra /health không cần api key, trả 200 ok và không lộ thông tin hạ tầng
    client = TestClient(app)
    response = client.get("/health")

    assert response.status_code == 200
    payload = response.json()
    assert payload["status"] == "ok"
    assert payload["service"] == "agent-server"
    assert "environment" in payload
    assert "redis" not in payload
    assert "redis_url" not in payload
    assert "api_key" not in payload
