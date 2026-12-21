import asyncio
import json
from dataclasses import dataclass
from re import fullmatch
from uuid import UUID

import httpx2

from backend.app.core.config import HttpEndpoint, Settings
from backend.app.evaluations.schemas import DatasetCase, HttpTargetConfig, validate_db_text
from backend.app.gateway.base import GatewayError

MAX_RESPONSE_BYTES = 256_000


class HttpTargetError(GatewayError):
    def __init__(self, code: str, message: str, status_code: int) -> None:
        super().__init__(code, message)
        self.status_code = status_code


@dataclass(frozen=True)
class HttpTargetResponse:
    text: str
    status_code: int
    trace_id: str | None = None


def approved_endpoint(
    settings: Settings, organization_id: UUID, target: HttpTargetConfig
) -> HttpEndpoint | None:
    endpoint = settings.http_target_endpoints.get(organization_id, {}).get(target.endpoint_id)
    return endpoint if endpoint is not None and endpoint.url == target.url else None


def response_text(body: bytes, path: str, status_code: int) -> str:
    try:
        value = json.loads(body)
        for field in path.split("."):
            if not isinstance(value, dict):
                raise ValueError
            value = value[field]
        if not isinstance(value, str):
            raise ValueError
        return validate_db_text(value)
    except ValueError, KeyError, RecursionError:
        raise HttpTargetError(
            "invalid_http_response",
            "The HTTP target response did not contain the expected text.",
            status_code,
        ) from None


async def execute_http_target(
    settings: Settings,
    organization_id: UUID,
    target: HttpTargetConfig,
    run_id: UUID,
    case: DatasetCase,
    repeat: int = 1,
    attempt: int = 1,
) -> HttpTargetResponse:
    endpoint = approved_endpoint(settings, organization_id, target)
    if endpoint is None:
        raise GatewayError(
            "http_endpoint_unavailable", "The frozen HTTP endpoint is no longer approved."
        )

    payload: dict[str, object] = {
        target.messages_field: [message.model_dump() for message in case.input.messages]
    }
    if target.case_id_field is not None:
        payload[target.case_id_field] = case.id
    headers = {
        "Accept": "application/json",
        "Accept-Encoding": "identity",
        "X-Eval-Run-ID": str(run_id),
        "X-Eval-Case-ID": case.id,
        "X-Eval-Repeat": str(repeat),
        "X-Eval-Attempt": str(attempt),
    }
    if target.supports_idempotency and endpoint.supports_idempotency:
        headers["Idempotency-Key"] = f"{run_id}.{case.id}.{repeat}"
    if endpoint.bearer_token is not None:
        headers["Authorization"] = f"Bearer {endpoint.bearer_token.get_secret_value()}"

    try:
        async with (
            asyncio.timeout(target.timeout_seconds),
            httpx2.AsyncClient(
                timeout=target.timeout_seconds, follow_redirects=False, trust_env=False
            ) as client,
            client.stream("POST", str(endpoint.url), json=payload, headers=headers) as response,
        ):
            status_code = response.status_code
            if not response.is_success:
                raise HttpTargetError(
                    "http_target_status",
                    "The HTTP target returned a non-success status.",
                    status_code,
                )
            if response.headers.get("content-encoding", "identity").lower() != "identity":
                raise HttpTargetError(
                    "invalid_http_response",
                    "The HTTP target returned an unsupported encoding.",
                    status_code,
                )
            body = bytearray()
            async for chunk in response.aiter_raw():
                if len(body) + len(chunk) > MAX_RESPONSE_BYTES:
                    raise HttpTargetError(
                        "http_response_too_large",
                        "The HTTP target response exceeded 256 KB.",
                        status_code,
                    )
                body.extend(chunk)
            return HttpTargetResponse(
                response_text(bytes(body), target.response_path, status_code),
                status_code,
                trace_id
                if (trace_id := response.headers.get("x-trace-id"))
                and fullmatch(r"[A-Za-z0-9_.:-]{1,120}", trace_id)
                else None,
            )
    except TimeoutError, httpx2.TimeoutException:
        raise GatewayError("http_target_timeout", "The HTTP target request timed out.") from None
    except httpx2.RequestError:
        raise GatewayError(
            "http_target_error", "The HTTP target request could not be completed."
        ) from None
