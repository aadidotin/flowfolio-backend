"""Global exception handlers producing the uniform error body.

Error body: {"message": str, "data"?: any, "errors"?: [{"field": str, "message": str}]}
`data` and `errors` are omitted when empty. Every error response carries X-Request-ID.
"""

import logging
from typing import Any

from fastapi import FastAPI, Request
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse
from starlette.exceptions import HTTPException as StarletteHTTPException

from app.exceptions.custom import AppException
from app.middlewares.access_log import loggable_path
from app.middlewares.request_id import REQUEST_ID_HEADER, get_request_id

logger = logging.getLogger("app.errors")


def error_response(
    status_code: int,
    message: str,
    *,
    data: Any = None,
    errors: list[dict[str, str]] | None = None,
    headers: dict[str, str] | None = None,
) -> JSONResponse:
    body: dict[str, Any] = {"message": message}
    if data is not None:
        body["data"] = data
    if errors:
        body["errors"] = errors
    response_headers = dict(headers or {})
    request_id = get_request_id()
    if request_id:
        response_headers[REQUEST_ID_HEADER] = request_id
    return JSONResponse(status_code=status_code, content=body, headers=response_headers)


def _field_path(loc: tuple[Any, ...]) -> str:
    # Drop the source prefix ("body", "query", "path", ...) for a frontend-friendly name.
    parts = loc[1:] if len(loc) > 1 and loc[0] in {"body", "query", "path", "header", "cookie"} else loc
    return ".".join(str(part) for part in parts)


async def app_exception_handler(request: Request, exc: AppException) -> JSONResponse:
    return error_response(
        exc.status_code, exc.message, data=exc.data, errors=exc.errors, headers=exc.headers
    )


async def validation_exception_handler(request: Request, exc: RequestValidationError) -> JSONResponse:
    errors = [
        {"field": _field_path(tuple(err.get("loc", ()))), "message": err.get("msg", "Invalid value")}
        for err in exc.errors()
    ]
    return error_response(422, "Validation failed", errors=errors)


async def http_exception_handler(request: Request, exc: StarletteHTTPException) -> JSONResponse:
    # Covers unknown routes (404), wrong methods (405) and HTTPExceptions raised by FastAPI itself.
    message = exc.detail if isinstance(exc.detail, str) else "Request failed"
    return error_response(exc.status_code, message, headers=getattr(exc, "headers", None))


async def unhandled_exception_handler(request: Request, exc: Exception) -> JSONResponse:
    # Never leak internals: log the full traceback, return a generic body.
    logger.exception(
        "Unhandled error on %s %s (request_id=%s)", request.method, loggable_path(request.url.path), get_request_id()
    )
    return error_response(500, "Internal server error")


def register_exception_handlers(app: FastAPI) -> None:
    app.add_exception_handler(AppException, app_exception_handler)  # type: ignore[arg-type]
    app.add_exception_handler(RequestValidationError, validation_exception_handler)  # type: ignore[arg-type]
    app.add_exception_handler(StarletteHTTPException, http_exception_handler)  # type: ignore[arg-type]
    app.add_exception_handler(Exception, unhandled_exception_handler)
