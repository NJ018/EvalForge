from pathlib import Path
from re import fullmatch
from typing import Literal, Self
from uuid import UUID

from pydantic import BaseModel, HttpUrl, RedisDsn, SecretStr, ValidationError, model_validator
from pydantic_settings import BaseSettings, SettingsConfigDict
from sqlalchemy.engine import make_url
from sqlalchemy.exc import ArgumentError


class Settings(BaseSettings):
    model_config = SettingsConfigDict(
        env_file=Path(__file__).resolve().parents[3] / ".env",
        extra="ignore",
        hide_input_in_errors=True,
    )

    app_env: Literal["development", "test", "staging", "production"] = "development"
    database_url: SecretStr
    redis_url: SecretStr
    frontend_origin: HttpUrl = HttpUrl("http://localhost:3000")
    dev_organization_tokens: dict[UUID, SecretStr] = {}
    live_model_keys: dict[UUID, dict[str, SecretStr]] = {}
    log_level: Literal["DEBUG", "INFO", "WARNING", "ERROR"] = "INFO"

    @model_validator(mode="after")
    def validate_configuration(self) -> Self:
        try:
            database = make_url(self.database_url.get_secret_value())
        except ArgumentError:
            raise ValueError("DATABASE_URL must be a SQLAlchemy PostgreSQL URL") from None
        if database.drivername != "postgresql+asyncpg" or not database.database:
            raise ValueError("DATABASE_URL must select an asyncpg database")

        try:
            RedisDsn(self.redis_url.get_secret_value())
        except ValidationError:
            raise ValueError("REDIS_URL must be a redis:// or rediss:// URL") from None

        origin = self.frontend_origin
        if (
            origin.path != "/"
            or origin.query is not None
            or origin.fragment is not None
            or origin.username is not None
            or origin.password is not None
        ):
            raise ValueError("FRONTEND_ORIGIN must be an HTTP origin without a path or credentials")

        if self.dev_organization_tokens and self.app_env not in {"development", "test"}:
            raise ValueError("Development tokens require a development or test environment")
        tokens = [token.get_secret_value() for token in self.dev_organization_tokens.values()]
        if any(not fullmatch(r"[A-Za-z0-9_-]{24,128}", token) for token in tokens):
            raise ValueError("Development tokens must be 24 to 128 URL-safe characters")
        if len(tokens) != len(set(tokens)):
            raise ValueError("Development tokens must be unique across organizations")
        for models in self.live_model_keys.values():
            for model, key in models.items():
                if not fullmatch(r"(openai|anthropic)/[A-Za-z0-9][A-Za-z0-9._-]{0,149}", model):
                    raise ValueError("Live models must use an OpenAI or Anthropic chat model ID")
                if not key.get_secret_value().strip():
                    raise ValueError("Live models require a provider key")
        return self


class SecretReference(BaseModel):
    """An external secret identifier suitable for storing in model configuration."""

    name: str

    @model_validator(mode="after")
    def validate_name(self) -> Self:
        if not fullmatch(r"[A-Za-z0-9][A-Za-z0-9_./-]{0,127}", self.name):
            raise ValueError("Secret references must use a valid lookup name")
        return self
