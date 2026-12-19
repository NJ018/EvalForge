from collections.abc import Mapping
from http import HTTPStatus
from typing import Any, cast

from fastapi import Request
from fastapi.exceptions import RequestValidationError
from starlette.exceptions import HTTPException
from starlette.responses import JSONResponse


class ApiError(HTTPException):
    def __init__(
        self, status_code: int, code: str, message: str, headers: Mapping[str, str] | None = None
    ) -> None:
        super().__init__(status_code, detail=message, headers=headers)
        self.code = code


def error_response(
    request: Request,
    error: ApiError,
    details: dict[str, Any] | None = None,
) -> JSONResponse:
    body: dict[str, Any] = {
        "code": error.code,
        "message": error.detail,
        "request_id": request.state.request_id,
    }
    if details:
        body["details"] = details
    return JSONResponse(
        status_code=error.status_code, content={"error": body}, headers=error.headers
    )


async def handle_http_error(request: Request, exception: Exception) -> JSONResponse:
    error = cast(HTTPException, exception)
    if not isinstance(error, ApiError):
        status = HTTPStatus(error.status_code)
        error = ApiError(status.value, status.name.lower(), status.phrase, error.headers)
    return error_response(request, error)


async def handle_validation_error(request: Request, exception: Exception) -> JSONResponse:
    error = cast(RequestValidationError, exception)
    return error_response(
        request,
        ApiError(422, "validation_error", "The request contains invalid fields."),
        {"issues": [issue["type"] for issue in error.errors()]},
    )
