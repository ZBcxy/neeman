from __future__ import annotations


class ModelError(RuntimeError):
    """Base error for model provider failures."""


class ModelInvalidResponseError(ModelError, ValueError):
    """The provider returned a response that violates the expected contract."""


class ModelAuthenticationError(ModelError):
    """The provider rejected the configured credentials."""


class ModelRateLimitError(ModelError):
    """The provider rate-limited the request."""


class ModelContextLengthError(ModelError):
    """The request exceeded the provider's context window."""


class ModelInvalidRequestError(ModelError):
    """The provider rejected the request as malformed or unsupported."""


class ModelTransientError(ModelError):
    """A retryable transport or upstream provider failure."""


_CONTEXT_LENGTH_HINTS = (
    "context length",
    "context_length",
    "context window",
    "maximum context",
    "too many tokens",
    "token limit",
)


def translate_provider_error(exc: Exception, protocol: str) -> ModelError:
    """Translate provider SDK exceptions into NE'EMAN's unified error family."""
    if isinstance(exc, ModelError):
        return exc
    name = type(exc).__name__
    status = getattr(exc, "status_code", None)
    if isinstance(status, bool) or not isinstance(status, int):
        status = getattr(getattr(exc, "response", None), "status_code", None)
    message = str(exc).lower()
    prefix = f"{protocol} model provider"

    if name in {"AuthenticationError", "PermissionDeniedError"} or status in {401, 403}:
        return ModelAuthenticationError(f"{prefix} authentication failed: {exc}")
    if name == "RateLimitError" or status == 429:
        return ModelRateLimitError(f"{prefix} rate limit reached: {exc}")
    if any(hint in message for hint in _CONTEXT_LENGTH_HINTS):
        return ModelContextLengthError(f"{prefix} context length exceeded: {exc}")
    if (
        name in {"APITimeoutError", "APIConnectionError", "InternalServerError"}
        or (isinstance(status, int) and status >= 500)
    ):
        return ModelTransientError(f"{prefix} transient failure: {exc}")
    if name == "BadRequestError" or status == 400:
        return ModelInvalidRequestError(f"{prefix} rejected the request: {exc}")
    return ModelError(f"{prefix} error: {exc}")
