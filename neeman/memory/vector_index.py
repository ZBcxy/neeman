"""Optional external vector-index backends for memory retrieval.

The default NE'EMAN memory store ranks candidates locally in SQLite. This
module adds a Qdrant-compatible HTTP vector backend without introducing a
hard dependency on the Qdrant client library. Only scope metadata and vectors
are sent to Qdrant; memory content stays in the SQLite store.
"""

from __future__ import annotations

import json
import math
import os
import re
import urllib.error
import urllib.parse
import urllib.request
import uuid
from collections.abc import Callable, Sequence
from dataclasses import dataclass
from threading import RLock
from typing import Any


class VectorIndexError(RuntimeError):
    """Raised when a vector-index backend request fails."""


@dataclass(frozen=True)
class VectorHit:
    memory_id: str
    score: float


_DEFAULT_COLLECTION = "neeman_memory"
_COLLECTION_RE = re.compile(r"^[A-Za-z0-9_-]{1,64}$")


def _validate_nonempty_text(value: Any, field_name: str) -> str:
    if not isinstance(value, str) or not value.strip():
        raise ValueError(f"{field_name} must be a non-empty string.")
    return value.strip()


def _validate_vector(vector: Any) -> list[float]:
    if not isinstance(vector, (list, tuple)) or not vector:
        raise ValueError("Vector must be a non-empty sequence of finite numbers.")
    values: list[float] = []
    for item in vector:
        if (
            isinstance(item, bool)
            or not isinstance(item, (int, float))
            or not math.isfinite(float(item))
        ):
            raise ValueError("Vector values must be finite numbers.")
        values.append(float(item))
    return values


def _validate_tags(tags: Any) -> list[str] | None:
    if tags is None:
        return None
    if not isinstance(tags, (list, tuple)) or any(
        not isinstance(tag, str) or not tag.strip() for tag in tags
    ):
        raise ValueError("tags must be a list of non-empty strings.")
    return [tag.strip() for tag in tags]


def _point_uuid(memory_id: str) -> str:
    return str(uuid.uuid5(uuid.NAMESPACE_URL, f"neeman-memory:{memory_id}"))


class QdrantVectorIndex:
    """Minimal Qdrant HTTP REST vector backend.

    Scope isolation is enforced twice: the Qdrant search request always carries
    a mandatory `scope`/`scope_id` filter, and returned payloads are validated
    before hits are accepted. Payloads intentionally never include memory
    content.
    """

    def __init__(
        self,
        *,
        url: str,
        collection: str = _DEFAULT_COLLECTION,
        api_key: str | None = None,
        timeout: float = 10.0,
        vector_size: int | None = None,
        transport: Callable[[str, str, dict[str, str], Any | None], tuple[int, Any]] | None = None,
    ) -> None:
        resolved_url = _validate_nonempty_text(url, "url").rstrip("/")
        parsed = urllib.parse.urlparse(resolved_url)
        if parsed.scheme not in {"http", "https"} or not parsed.netloc:
            raise ValueError("url must be an http(s) URL with a host.")
        if not isinstance(collection, str) or not _COLLECTION_RE.match(collection.strip()):
            raise ValueError(
                "collection must contain only letters, digits, '_' or '-' (max 64 chars)."
            )
        if api_key is not None and (
            not isinstance(api_key, str) or not api_key.strip()
        ):
            raise ValueError("api_key must be a non-empty string or None.")
        if (
            isinstance(timeout, bool)
            or not isinstance(timeout, (int, float))
            or not math.isfinite(float(timeout))
            or timeout <= 0
        ):
            raise ValueError("timeout must be a positive finite number.")
        if vector_size is not None and (
            isinstance(vector_size, bool)
            or not isinstance(vector_size, int)
            or vector_size < 1
        ):
            raise ValueError("vector_size must be a positive integer or None.")
        if transport is not None and not callable(transport):
            raise TypeError("transport must be callable or None.")

        self.url = resolved_url
        self.collection = collection.strip()
        self.api_key = api_key.strip() if api_key is not None else None
        self.timeout = float(timeout)
        self.vector_size = vector_size
        self._transport = transport
        self._lock = RLock()
        self._collection_ready = False

    @classmethod
    def from_env(cls) -> "QdrantVectorIndex":
        url = os.getenv("NEEMAN_QDRANT_URL", "http://localhost:6333")
        collection = os.getenv("NEEMAN_QDRANT_COLLECTION", _DEFAULT_COLLECTION)
        api_key = os.getenv("NEEMAN_QDRANT_API_KEY") or None
        timeout_raw = os.getenv("NEEMAN_QDRANT_TIMEOUT", "10")
        try:
            timeout = float(timeout_raw)
        except ValueError as exc:
            raise ValueError("NEEMAN_QDRANT_TIMEOUT must be a number.") from exc
        size_raw = os.getenv("NEEMAN_QDRANT_VECTOR_SIZE")
        vector_size: int | None = None
        if size_raw:
            try:
                vector_size = int(size_raw)
            except ValueError as exc:
                raise ValueError(
                    "NEEMAN_QDRANT_VECTOR_SIZE must be an integer."
                ) from exc
        return cls(
            url=url,
            collection=collection,
            api_key=api_key,
            timeout=timeout,
            vector_size=vector_size,
        )

    def _urllib_transport(
        self,
        method: str,
        url: str,
        headers: dict[str, str],
        payload: Any | None,
    ) -> tuple[int, Any]:
        body = None
        if payload is not None:
            body = json.dumps(payload, ensure_ascii=False).encode("utf-8")
        request = urllib.request.Request(
            url,
            data=body,
            headers=headers,
            method=method,
        )
        try:
            with urllib.request.urlopen(request, timeout=self.timeout) as response:
                status = response.status
                raw = response.read()
        except urllib.error.HTTPError as exc:
            status = exc.code
            raw = exc.read()
        except urllib.error.URLError as exc:
            raise VectorIndexError(f"Qdrant request failed: {exc.reason}") from exc
        if not raw:
            return status, None
        try:
            parsed = json.loads(raw.decode("utf-8"))
        except (UnicodeDecodeError, json.JSONDecodeError) as exc:
            raise VectorIndexError("Qdrant returned a non-JSON response.") from exc
        return status, parsed

    def _request(self, method: str, path: str, payload: Any | None = None) -> Any:
        url = f"{self.url}{path}"
        headers = {"Content-Type": "application/json", "Accept": "application/json"}
        if self.api_key is not None:
            headers["api-key"] = self.api_key
        if self._transport is None:
            status, data = self._urllib_transport(method, url, headers, payload)
        else:
            try:
                result = self._transport(method, url, headers, payload)
                if not isinstance(result, tuple) or len(result) != 2:
                    raise VectorIndexError(
                        "Qdrant transport must return a (status, body) tuple."
                    )
                status, data = result
            except VectorIndexError:
                raise
            except Exception as exc:
                raise VectorIndexError(f"Qdrant request failed: {exc}") from exc
        if not isinstance(status, int) or not 200 <= status < 300:
            snippet = str(data)[:200]
            raise VectorIndexError(
                f"Qdrant request failed with status {status}: {snippet}"
            )
        return data

    @staticmethod
    def _extract_result(payload: Any) -> Any:
        if isinstance(payload, dict) and "result" in payload:
            return payload["result"]
        return payload

    def _ensure_collection(self, vector_size: int) -> None:
        if vector_size < 1:
            raise ValueError("Vector size must be positive.")
        with self._lock:
            if self.vector_size is not None and self.vector_size != vector_size:
                raise ValueError(
                    "Vector dimension mismatch: expected "
                    f"{self.vector_size}, got {vector_size}."
                )
            if self.vector_size is None:
                self.vector_size = vector_size
            if self._collection_ready:
                return
            result = self._request(
                "PUT",
                f"/collections/{self.collection}",
                {
                    "vectors": {
                        "size": self.vector_size,
                        "distance": "Cosine",
                    }
                },
            )
            self._extract_result(result)
            self._collection_ready = True

    def upsert(
        self,
        memory_id: str,
        vector: Sequence[float],
        *,
        scope: str,
        scope_id: str,
        kind: str | None = None,
        tags: Sequence[str] | None = None,
    ) -> None:
        memory_id = _validate_nonempty_text(memory_id, "memory_id")
        scope = _validate_nonempty_text(scope, "scope")
        scope_id = _validate_nonempty_text(scope_id, "scope_id")
        if kind is not None:
            kind = _validate_nonempty_text(kind, "kind")
        normalized_tags = _validate_tags(tags)
        values = _validate_vector(vector)
        self._ensure_collection(len(values))
        payload: dict[str, Any] = {
            "memory_id": memory_id,
            "scope": scope,
            "scope_id": scope_id,
        }
        if kind is not None:
            payload["kind"] = kind
        if normalized_tags:
            payload["tags"] = normalized_tags
        self._request(
            "PUT",
            f"/collections/{self.collection}/points?wait=true",
            {
                "points": [
                    {
                        "id": _point_uuid(memory_id),
                        "vector": values,
                        "payload": payload,
                    }
                ]
            },
        )

    def delete(self, memory_id: str) -> None:
        memory_id = _validate_nonempty_text(memory_id, "memory_id")
        with self._lock:
            if not self._collection_ready:
                return
        self._request(
            "POST",
            f"/collections/{self.collection}/points/delete?wait=true",
            {"points": [_point_uuid(memory_id)]},
        )

    def search(
        self,
        vector: Sequence[float],
        *,
        scope: str,
        scope_id: str,
        kind: str | None = None,
        tags: Sequence[str] | None = None,
        limit: int = 10,
    ) -> list[VectorHit]:
        scope = _validate_nonempty_text(scope, "scope")
        scope_id = _validate_nonempty_text(scope_id, "scope_id")
        if kind is not None:
            kind = _validate_nonempty_text(kind, "kind")
        normalized_tags = _validate_tags(tags)
        if isinstance(limit, bool) or not isinstance(limit, int) or limit < 1:
            raise ValueError("limit must be a positive integer.")
        values = _validate_vector(vector)
        self._ensure_collection(len(values))

        must: list[dict[str, Any]] = [
            {"key": "scope", "match": {"value": scope}},
            {"key": "scope_id", "match": {"value": scope_id}},
        ]
        if kind is not None:
            must.append({"key": "kind", "match": {"value": kind}})
        if normalized_tags:
            must.append({"key": "tags", "match": {"any": normalized_tags}})
        result = self._request(
            "POST",
            f"/collections/{self.collection}/points/search",
            {
                "vector": values,
                "limit": limit,
                "with_payload": True,
                "filter": {"must": must},
            },
        )
        points = self._extract_result(result)
        if not isinstance(points, list):
            raise VectorIndexError("Qdrant search response is missing a result list.")
        hits: list[VectorHit] = []
        for point in points:
            if not isinstance(point, dict):
                continue
            score = point.get("score")
            payload = point.get("payload")
            if (
                isinstance(score, bool)
                or not isinstance(score, (int, float))
                or not math.isfinite(float(score))
                or not isinstance(payload, dict)
            ):
                continue
            hit_memory_id = payload.get("memory_id")
            hit_scope = payload.get("scope")
            hit_scope_id = payload.get("scope_id")
            # Defense in depth: never accept a hit outside the caller's scope.
            if not isinstance(hit_memory_id, str) or not hit_memory_id.strip():
                continue
            if hit_scope != scope or hit_scope_id != scope_id:
                continue
            hits.append(
                VectorHit(
                    memory_id=hit_memory_id,
                    score=float(score),
                )
            )
        hits.sort(key=lambda item: (-item.score, item.memory_id))
        return hits


def build_vector_index_from_env() -> QdrantVectorIndex | None:
    """Build the configured vector backend; default is local SQLite scoring."""
    backend = (os.getenv("NEEMAN_VECTOR_BACKEND") or "local").strip().lower()
    if backend in {"", "local", "sqlite", "none"}:
        return None
    if backend == "qdrant":
        return QdrantVectorIndex.from_env()
    raise ValueError(
        f"Unsupported vector backend: {backend} (expected local or qdrant)."
    )
