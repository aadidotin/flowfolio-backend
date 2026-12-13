"""Application exceptions.

Services raise these for expected failures; the global handlers turn them into
the uniform error body with the right HTTP status code.
"""

from typing import Any


class AppException(Exception):
    status_code: int = 500
    default_message: str = "Internal server error"

    def __init__(
        self,
        message: str | None = None,
        *,
        data: Any = None,
        errors: list[dict[str, str]] | None = None,
        headers: dict[str, str] | None = None,
    ) -> None:
        self.message = message or self.default_message
        self.data = data
        self.errors = errors
        self.headers = headers
        super().__init__(self.message)


class BadRequestError(AppException):
    status_code = 400
    default_message = "Bad request"


class UnauthorizedError(AppException):
    status_code = 401
    default_message = "Not authenticated"

    def __init__(self, message: str | None = None, **kwargs: Any) -> None:
        kwargs.setdefault("headers", {"WWW-Authenticate": "Bearer"})
        super().__init__(message, **kwargs)


class ForbiddenError(AppException):
    status_code = 403
    default_message = "Forbidden"


class NotFoundError(AppException):
    status_code = 404
    default_message = "Resource not found"


class ConflictError(AppException):
    status_code = 409
    default_message = "Resource conflict"


class GoneError(AppException):
    """The resource existed but can no longer be used (e.g. an expired invite)."""

    status_code = 410
    default_message = "No longer available"


class PayloadTooLargeError(AppException):
    status_code = 413
    default_message = "Request body too large"


class UnsupportedMediaTypeError(AppException):
    status_code = 415
    default_message = "Unsupported file type"


class TooManyRequestsError(AppException):
    status_code = 429
    default_message = "Too many attempts. Try again later."

    def __init__(self, retry_after_seconds: int, message: str | None = None) -> None:
        super().__init__(message, headers={"Retry-After": str(max(1, retry_after_seconds))})


class UnprocessableError(AppException):
    """A well-formed request that breaks a business rule (e.g. a move that would
    create a cycle). Uses the same {field, message} errors as schema validation."""

    status_code = 422
    default_message = "Validation failed"

    @classmethod
    def for_field(cls, field: str, message: str) -> "UnprocessableError":
        return cls(errors=[{"field": field, "message": message}])
