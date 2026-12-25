"""One error shape for the whole API.

The Flutter client parses this once, so every module must use it. That is why
these live in core and not in a feature module.
"""

from __future__ import annotations

from typing import Any

from fastapi import Request, status
from fastapi.responses import JSONResponse


class AppError(Exception):
    code = "app_error"
    status_code = status.HTTP_400_BAD_REQUEST

    def __init__(self, message: str, *, details: Any = None) -> None:
        super().__init__(message)
        self.message = message
        self.details = details


class NotFound(AppError):
    code = "not_found"
    status_code = status.HTTP_404_NOT_FOUND


class Conflict(AppError):
    code = "conflict"
    status_code = status.HTTP_409_CONFLICT


class Unauthorized(AppError):
    code = "unauthorized"
    status_code = status.HTTP_401_UNAUTHORIZED


class Unavailable(AppError):
    """The service is up and the feature is not ready to serve. Not the caller's fault."""

    code = "unavailable"
    status_code = status.HTTP_503_SERVICE_UNAVAILABLE


class Forbidden(AppError):
    """The caller may not do this, whatever they send."""

    code = "forbidden"
    status_code = status.HTTP_403_FORBIDDEN


class ValidationFailed(AppError):
    code = "validation_failed"
    status_code = 422


async def app_error_handler(_: Request, exc: AppError) -> JSONResponse:
    body: dict[str, Any] = {"error": {"code": exc.code, "message": exc.message}}
    if exc.details is not None:
        body["error"]["details"] = exc.details
    return JSONResponse(status_code=exc.status_code, content=body)
