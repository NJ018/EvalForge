import asyncio
from uuid import uuid4

import pytest
from fastapi.testclient import TestClient
from pydantic import ValidationError

from backend.app.core.config import Settings
from backend.app.gateway.mock import MOCK_MODEL, MockModelGateway, MockTarget
from backend.app.main import create_app


def local_settings(**overrides: object) -> Settings:
    values = {
        "app_env": "test",
        "database_url": "postgresql+asyncpg://test:test@127.0.0.1:1/test",
        "redis_url": "redis://127.0.0.1:1/0",
        "frontend_origin": "http://localhost:3000",
        "dev_organization_tokens": {},
        **overrides,
    }
    return Settings(_env_file=None, **values)


def test_health_reports_liveness_and_unavailable_dependencies() -> None:
    with TestClient(create_app(local_settings())) as client:
        assert client.get("/health/live").json() == {"status": "live"}
        response = client.get("/health/ready")
        assert response.status_code == 503
        assert response.json()["error"]["code"] == "service_unavailable"
        assert response.json()["error"]["request_id"] == response.headers["X-Request-ID"]


def test_authentication_is_required_before_querying_projects() -> None:
    with TestClient(create_app(local_settings())) as client:
        response = client.get("/api/v1/projects")
        assert response.status_code == 401
        assert response.headers["WWW-Authenticate"] == "Bearer"
        assert response.json()["error"]["code"] == "authentication_required"


def test_development_credentials_are_rejected_in_production_config() -> None:
    credential = "production-test-must-reject-local-token"
    with pytest.raises(ValidationError, match="Development tokens require") as exc:
        local_settings(app_env="production", dev_organization_tokens={uuid4(): credential})
    assert credential not in str(exc.value)


def test_staging_environment_ignores_local_credential_file(tmp_path, monkeypatch) -> None:
    env_file = tmp_path / "development.env"
    org = uuid4()
    env_file.write_text(f'DEV_ORGANIZATION_TOKENS={{"{org}":"a-valid-development-token-value"}}\n')
    monkeypatch.setenv("APP_ENV", "staging")
    monkeypatch.setenv("DEV_ORGANIZATION_TOKENS", "{}")
    settings = Settings(
        _env_file=env_file,
        database_url="postgresql+asyncpg://test@127.0.0.1:1/test",
        redis_url="redis://127.0.0.1:1/0",
    )
    assert settings.dev_organization_tokens == {}


def test_invalid_frontend_origin_is_rejected() -> None:
    with pytest.raises(ValidationError, match="FRONTEND_ORIGIN"):
        local_settings(frontend_origin="https://example.test/path")


def test_mock_target_is_deterministic_and_rejects_unknown_fixtures() -> None:
    target = MockTarget(MockModelGateway())
    first = asyncio.run(target.execute("arithmetic"))
    assert first.model_id == MOCK_MODEL
    assert first.text == "4"
    assert asyncio.run(target.execute("arithmetic")) == first
    with pytest.raises(ValueError, match="Unknown target fixture"):
        asyncio.run(target.execute("missing"))
