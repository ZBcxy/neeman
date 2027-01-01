from __future__ import annotations

from collections.abc import AsyncIterator
from typing import Any, Protocol, runtime_checkable

from neeman.models.types import ModelCapabilities, ModelRequest, ModelResponse


@runtime_checkable
class ModelProvider(Protocol):
    """Protocol implemented by concrete model provider wire adapters."""

    protocol: str
    capabilities: ModelCapabilities

    async def generate(self, request: ModelRequest) -> ModelResponse: ...

    def stream(self, request: ModelRequest) -> AsyncIterator[str]: ...

    async def close(self) -> None: ...


class BaseModelProvider:
    """Shared lifecycle helpers for provider adapters."""

    protocol: str = ""
    capabilities = ModelCapabilities()

    def __init__(self, client: Any) -> None:
        self.client = client

    async def close(self) -> None:
        close = getattr(self.client, "close", None)
        if callable(close):
            try:
                result = close()
                if hasattr(result, "__await__"):
                    await result
            except RuntimeError as exc:
                # A client used on an execution loop that has already exited
                # cannot be closed from another loop; its transport is gone.
                if "event loop is closed" not in str(exc).lower():
                    raise
