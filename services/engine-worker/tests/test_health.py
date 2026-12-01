from fastapi.testclient import TestClient

from app.health import health_app
from app.tasks import celery_app


def test_health():
    with TestClient(health_app) as client:
        r = client.get("/health")
        assert r.status_code == 200
        assert r.json()["status"] == "ok"
        assert r.json()["service"] == "engine-worker"
    assert "run_job" in celery_app.tasks
