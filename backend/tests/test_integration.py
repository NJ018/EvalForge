import os
from secrets import token_urlsafe
from uuid import uuid4

import pytest
from celery.contrib.testing.worker import start_worker
from fastapi.testclient import TestClient

from backend.app.core.config import Settings
from backend.app.gateway.mock import MOCK_MODEL
from backend.app.main import create_app
from backend.app.workers.worker import create_worker

pytestmark = pytest.mark.skipif(
    os.getenv("EVALFORGE_INTEGRATION") != "1",
    reason="Requires a migrated PostgreSQL and Redis test instance",
)


def test_project_is_scoped_and_persists_across_app_restarts() -> None:
    first, second = token_urlsafe(), token_urlsafe()
    settings = Settings(
        app_env="test",
        dev_organization_tokens={uuid4(): first, uuid4(): second},
    )
    first_headers = {"Authorization": f"Bearer {first}"}
    second_headers = {"Authorization": f"Bearer {second}"}
    with TestClient(create_app(settings)) as client:
        assert client.get("/health/ready").status_code == 200
        attempted_scope = "cannot-select-this-organization"
        invalid = client.post(
            "/api/v1/projects",
            headers=first_headers,
            json={"name": "Example", "organization_id": attempted_scope},
        )
        assert invalid.status_code == 422
        assert attempted_scope not in invalid.text
        created = client.post(
            "/api/v1/projects", headers=first_headers, json={"name": "Synthetic benchmark"}
        )
        assert created.status_code == 201, created.text
        project = created.json()

    with TestClient(create_app(settings)) as restarted:
        response = restarted.get(f"/api/v1/projects/{project['id']}", headers=first_headers)
        assert response.status_code == 200
        assert response.headers["Cache-Control"] == "no-store"
        assert response.json() == project
        assert restarted.get("/api/v1/projects", headers=first_headers).json() == [project]
        assert restarted.get("/api/v1/projects", headers=second_headers).json() == []
        hidden = restarted.get(f"/api/v1/projects/{project['id']}", headers=second_headers)
        missing = restarted.get(f"/api/v1/projects/{uuid4()}", headers=second_headers)
        assert hidden.status_code == missing.status_code == 404
        assert hidden.json()["error"]["code"] == missing.json()["error"]["code"]


def test_redis_worker_executes_mock_target() -> None:
    worker = create_worker(Settings(app_env="test", dev_organization_tokens={}))
    queue = f"evalforge-test-{uuid4()}"
    with start_worker(worker, perform_ping_check=False, queues=[queue]):
        result = worker.send_task("evalforge.run_fixture", args=["arithmetic"], queue=queue)
        try:
            assert result.get(timeout=10) == {"model_id": MOCK_MODEL, "text": "4"}
        finally:
            result.forget()
