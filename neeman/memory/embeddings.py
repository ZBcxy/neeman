from __future__ import annotations

import math
import os
from typing import Any


class OpenAICompatibleEmbedder:
    """Model-backed embedding provider for OpenAI-compatible /embeddings APIs.

    The provider is asynchronous because model calls go through an async
    client. Use ``MemoryManager.asearch()`` or
    ``build_memory_context_async()`` when this embedder is configured.
    """

    def __init__(
        self,
        model: str,
        *,
        client: Any | None = None,
        api_key: str | None = None,
        base_url: str | None = None,
        timeout: float = 60.0,
        dimensions: int | None = None,
    ) -> None:
        if not isinstance(model, str) or not model.strip():
            raise ValueError("Embedding model cannot be empty.")
        if (
            isinstance(timeout, bool)
            or not isinstance(timeout, (int, float))
            or not math.isfinite(float(timeout))
            or timeout <= 0
        ):
            raise ValueError("timeout must be a positive finite number.")
        if dimensions is not None and (
            isinstance(dimensions, bool)
            or not isinstance(dimensions, int)
            or dimensions < 1
        ):
            raise ValueError("dimensions must be a positive integer or None.")
        self.model = model.strip()
        self.timeout = float(timeout)
        self.dimensions = dimensions
        if client is None:
            resolved_key = (
                api_key
                or os.getenv("NEEMAN_EMBEDDING_API_KEY")
                or os.getenv("NEEMAN_API_KEY")
            )
            if not resolved_key:
                raise ValueError(
                    "Required embedding credential is missing: "
                    "NEEMAN_EMBEDDING_API_KEY or NEEMAN_API_KEY."
                )
            resolved_base = (
                base_url
                or os.getenv("NEEMAN_EMBEDDING_BASE_URL")
                or os.getenv("NEEMAN_BASE_URL")
            )
            if not resolved_base:
                raise ValueError(
                    "Embedding base URL is required. "
                    "Set NEEMAN_EMBEDDING_BASE_URL or NEEMAN_BASE_URL."
                )
            from openai import AsyncOpenAI

            client = AsyncOpenAI(
                api_key=resolved_key,
                base_url=resolved_base,
                timeout=self.timeout,
                max_retries=2,
            )
            self._owns_client = True
        else:
            self._owns_client = False
        self.client = client

    @classmethod
    def from_env(
        cls,
        *,
        model: str | None = None,
        client: Any | None = None,
        dimensions: int | None = None,
        timeout: float = 60.0,
    ) -> "OpenAICompatibleEmbedder":
        resolved_model = model or os.getenv("NEEMAN_EMBEDDING_MODEL")
        if not resolved_model:
            raise ValueError(
                "Embedding model is required. "
                "Set NEEMAN_EMBEDDING_MODEL or pass model."
            )
        return cls(
            model=resolved_model,
            client=client,
            dimensions=dimensions,
            timeout=timeout,
        )

    @staticmethod
    def _validate_texts(texts: Any) -> list[str]:
        if not isinstance(texts, (list, tuple)):
            raise TypeError("texts must be a list of strings.")
        if any(not isinstance(text, str) for text in texts):
            raise TypeError("texts must be a list of strings.")
        return list(texts)

    async def embed_batch(self, texts: list[str]) -> list[list[float]]:
        validated = self._validate_texts(texts)
        if not validated:
            return []
        payload: dict[str, Any] = {
            "model": self.model,
            "input": validated,
        }
        if self.dimensions is not None:
            payload["dimensions"] = self.dimensions
        try:
            response = await self.client.embeddings.create(**payload)
        except Exception as exc:
            raise RuntimeError(
                f"Embedding provider request failed: {exc}"
            ) from exc
        data = getattr(response, "data", None)
        if not isinstance(data, (list, tuple)) or len(data) != len(validated):
            raise RuntimeError(
                "Embedding provider returned an unexpected number of embeddings."
            )
        indexed: list[tuple[int, Any]] = []
        for position, item in enumerate(data):
            item_index = getattr(item, "index", position)
            if (
                isinstance(item_index, bool)
                or not isinstance(item_index, int)
                or not 0 <= item_index < len(validated)
            ):
                raise RuntimeError(
                    "Embedding provider returned an invalid embedding index."
                )
            indexed.append((item_index, item))
        indexed.sort(key=lambda pair: pair[0])
        if [index for index, _ in indexed] != list(range(len(validated))):
            raise RuntimeError(
                "Embedding provider returned duplicate or missing embedding indexes."
            )
        vectors: list[list[float]] = []
        for _, item in indexed:
            raw_vector = getattr(item, "embedding", None)
            if not isinstance(raw_vector, (list, tuple)) or not raw_vector:
                raise RuntimeError(
                    "Embedding provider returned an invalid embedding vector."
                )
            values: list[float] = []
            for value in raw_vector:
                if (
                    isinstance(value, bool)
                    or not isinstance(value, (int, float))
                    or not math.isfinite(float(value))
                ):
                    raise RuntimeError(
                        "Embedding provider returned non-finite embedding values."
                    )
                values.append(float(value))
            vectors.append(values)
        if len({len(vector) for vector in vectors}) > 1:
            raise RuntimeError(
                "Embedding provider returned inconsistent embedding dimensions."
            )
        return vectors

    async def embed(self, text: str) -> list[float]:
        if not isinstance(text, str):
            raise TypeError("text must be a string.")
        vectors = await self.embed_batch([text])
        return vectors[0]

    async def aclose(self) -> None:
        if not self._owns_client:
            return
        close = getattr(self.client, "close", None)
        if callable(close):
            result = close()
            if hasattr(result, "__await__"):
                await result
