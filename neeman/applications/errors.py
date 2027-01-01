"""Shared application-layer errors with stable API status codes."""

from __future__ import annotations


class ApplicationError(Exception):
    """Base error for ApplicationService/API operations."""

    status_code = 400
    code = "application_error"

    def __init__(
        self,
        message: str,
        *,
        code: str | None = None,
        status_code: int | None = None,
    ) -> None:
        super().__init__(message)
        if code is not None:
            self.code = code
        if status_code is not None:
            self.status_code = status_code

    def to_dict(self) -> dict[str, object]:
        return {
            "code": self.code,
            "message": str(self),
        }


class ValidationError(ApplicationError):
    status_code = 400
    code = "validation_error"


class AuthenticationError(ApplicationError):
    status_code = 401
    code = "authentication_required"


class PermissionDeniedError(ApplicationError):
    status_code = 403
    code = "permission_denied"


class NotFoundError(ApplicationError):
    status_code = 404
    code = "not_found"


class ConflictError(ApplicationError):
    status_code = 409
    code = "conflict"


class PayloadTooLargeError(ApplicationError):
    status_code = 413
    code = "payload_too_large"
