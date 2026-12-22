from os import getenv
from pathlib import Path
from re import fullmatch
from typing import Annotated, Literal, Self
from uuid import UUID

from pydantic import (
    AwareDatetime,
    BaseModel,
    ConfigDict,
    Field,
    HttpUrl,
    RedisDsn,
    SecretStr,
    StringConstraints,
    ValidationError,
    field_validator,
    model_validator,
)
from pydantic_settings import BaseSettings, PydanticBaseSettingsSource, SettingsConfigDict
from sqlalchemy.engine import make_url
from sqlalchemy.exc import ArgumentError

EndpointId = Annotated[str, StringConstraints(pattern=r"^[a-z0-9][a-z0-9_-]{0,79}$")]
# Prompt generation runs inside the three-minute refinement worker lease. The cap leaves
# time for the database work before and after the model call.
MAX_GENERATION_TIMEOUT_SECONDS = 150
ProviderModelId = Annotated[
    str,
    StringConstraints(pattern=r"^(openai|anthropic)/[A-Za-z0-9][A-Za-z0-9._-]{0,149}$"),
]


class SecretReference(BaseModel):
    """An external secret identifier suitable for storing in model configuration."""

    name: str

    @model_validator(mode="after")
    def validate_name(self) -> Self:
        if not fullmatch(r"[A-Za-z0-9][A-Za-z0-9_./-]{0,127}", self.name):
            raise ValueError("Secret references must use a valid lookup name")
        return self


class ModelPricing(BaseModel):
    model_config = ConfigDict(extra="forbid")

    effective_at: AwareDatetime
    input_usd_per_million: float = Field(ge=0, allow_inf_nan=False)
    output_usd_per_million: float = Field(ge=0, allow_inf_nan=False)


class ModelCapabilities(BaseModel):
    model_config = ConfigDict(extra="forbid")

    display_name: str | None = Field(default=None, min_length=1, max_length=120)
    supports_structured_output: bool = True
    max_context_tokens: int | None = Field(default=None, gt=0)
    max_output_tokens: int | None = Field(default=None, gt=0)
    pricing: ModelPricing | None = None


class RegisteredModel(ModelCapabilities):
    enabled: bool = True
    secret_ref: SecretReference | None = None


class HttpEndpoint(BaseModel):
    model_config = ConfigDict(extra="forbid")

    url: HttpUrl
    bearer_token: SecretStr | None = None
    supports_idempotency: bool = False

    @field_validator("bearer_token")
    @classmethod
    def validate_token(cls, token: SecretStr | None) -> SecretStr | None:
        if token is not None and not fullmatch(r"[A-Za-z0-9._~+/-]+=*", token.get_secret_value()):
            raise ValueError("Expected a bearer token")
        return token


class AccessCredential(BaseModel):
    model_config = ConfigDict(extra="forbid")

    organization_id: UUID
    token: SecretStr
    role: Literal["viewer", "operator", "admin"]
    expires_at: AwareDatetime


class OrganizationLimits(BaseModel):
    model_config = ConfigDict(extra="forbid")

    projects: int = Field(default=25, ge=1, le=1000)
    active_jobs: int = Field(default=8, ge=2, le=1000)
    draft_calls_per_minute: int = Field(default=12, ge=1, le=1000)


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
    access_credentials: dict[EndpointId, AccessCredential] = {}
    organization_limits: OrganizationLimits = OrganizationLimits()
    audit_retention_days: int = Field(default=90, ge=7, le=3650)
    queue_alert_seconds: int = Field(default=300, ge=30, le=86400)
    generation_timeout_seconds: int = Field(default=120, ge=1, le=MAX_GENERATION_TIMEOUT_SECONDS)
    live_model_keys: dict[UUID, dict[ProviderModelId, SecretStr]] = {}
    model_registry: dict[UUID, dict[ProviderModelId, RegisteredModel]] = {}
    model_secrets: dict[UUID, dict[str, SecretStr]] = {}
    http_target_endpoints: dict[UUID, dict[EndpointId, HttpEndpoint]] = {}
    trace_verifier_tokens: dict[UUID, SecretStr] = {}
    log_level: Literal["DEBUG", "INFO", "WARNING", "ERROR"] = "INFO"

    @classmethod
    def settings_customise_sources(
        cls,
        settings_cls: type[BaseSettings],
        init_settings: PydanticBaseSettingsSource,
        env_settings: PydanticBaseSettingsSource,
        dotenv_settings: PydanticBaseSettingsSource,
        file_secret_settings: PydanticBaseSettingsSource,
    ) -> tuple[PydanticBaseSettingsSource, ...]:
        # Mapping sources merge. Old credentials in a local .env must not survive a rotation.
        environment = init_settings().get("app_env", getenv("APP_ENV", "development"))
        if environment in {"staging", "production"}:
            return init_settings, env_settings, file_secret_settings
        return init_settings, env_settings, dotenv_settings, file_secret_settings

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
        access_tokens = [item.token.get_secret_value() for item in self.access_credentials.values()]
        if any(not fullmatch(r"[A-Za-z0-9_-]{32,128}", token) for token in access_tokens):
            raise ValueError("Access tokens must be 32 to 128 URL-safe characters")
        verifier_tokens = [
            token.get_secret_value() for token in self.trace_verifier_tokens.values()
        ]
        if any(not fullmatch(r"[A-Za-z0-9_-]{24,128}", token) for token in verifier_tokens):
            raise ValueError("Trace verifier tokens must be 24 to 128 URL-safe characters")
        all_tokens = tokens + access_tokens + verifier_tokens
        if len(set(all_tokens)) != len(all_tokens):
            raise ValueError("Organization, access, and verifier credentials must be distinct")
        for credentials in (*self.live_model_keys.values(), *self.model_secrets.values()):
            for key in credentials.values():
                if not key.get_secret_value().strip():
                    raise ValueError("Live models require a provider key")
        for endpoints in self.http_target_endpoints.values():
            for endpoint in endpoints.values():
                url = endpoint.url
                local = self.app_env in {"development", "test"} and url.host in {
                    "127.0.0.1",
                    "[::1]",
                }
                if url.scheme != "https" and not local:
                    raise ValueError("HTTP targets require HTTPS outside local loopback testing")
                if any(
                    part is not None
                    for part in (url.username, url.password, url.query, url.fragment)
                ):
                    raise ValueError(
                        "Target URLs cannot include credentials, queries, or fragments"
                    )
        return self
