from __future__ import annotations

import hashlib
import inspect
import math
import re
from collections.abc import Sequence
from dataclasses import dataclass
from datetime import datetime, timezone
from typing import Any, Protocol, runtime_checkable

from neeman.memory.models import MemoryEntry


@runtime_checkable
class EmbeddingProvider(Protocol):
    """Synchronous text embedding provider used for semantic memory retrieval."""

    def embed(self, text: str) -> list[float]: ...


@runtime_checkable
class AsyncEmbeddingProvider(Protocol):
    """Asynchronous embedding provider (e.g. a model-backed /embeddings API)."""

    async def embed(self, text: str) -> list[float]: ...


class HashingEmbedder:
    """Deterministic local embedder for offline semantic-style retrieval.

    Tokens are hashed into a fixed-size signed bag-of-words vector and
    L2-normalized. This is not a trained neural embedding; it provides stable,
    dependency-free similarity scoring and can be replaced by a model-backed
    provider without changing the storage or runtime interfaces.
    """

    def __init__(self, dimensions: int = 256) -> None:
        if (
            isinstance(dimensions, bool)
            or not isinstance(dimensions, int)
            or dimensions < 8
        ):
            raise ValueError("dimensions must be an integer >= 8.")
        self.dimensions = dimensions

    def embed(self, text: str) -> list[float]:
        if not isinstance(text, str):
            raise TypeError("text must be a string.")
        vector = [0.0] * self.dimensions
        for token in tokenize(text):
            digest = hashlib.sha256(token.encode("utf-8")).digest()
            index = int.from_bytes(digest[:4], "big") % self.dimensions
            sign = 1.0 if digest[4] & 1 else -1.0
            vector[index] += sign
        norm = math.sqrt(sum(value * value for value in vector))
        if norm > 0:
            vector = [value / norm for value in vector]
        return vector


_WORD_RE = re.compile(r"[a-z0-9_]+")
_CJK_RE = re.compile(r"[\u3400-\u4dbf\u4e00-\u9fff]")


def tokenize(text: str) -> list[str]:
    """Tokenize Latin words/numbers plus individual CJK characters."""
    if not isinstance(text, str):
        raise TypeError("text must be a string.")
    lowered = text.casefold()
    tokens = _WORD_RE.findall(lowered)
    tokens.extend(_CJK_RE.findall(lowered))
    return tokens


def cosine_similarity(left: list[float], right: list[float]) -> float:
    if not left or len(left) != len(right):
        raise ValueError("Embedding vectors must have the same non-zero length.")
    numerator = sum(a * b for a, b in zip(left, right))
    left_norm = math.sqrt(sum(a * a for a in left))
    right_norm = math.sqrt(sum(b * b for b in right))
    if left_norm == 0 or right_norm == 0:
        return 0.0
    value = numerator / (left_norm * right_norm)
    return max(-1.0, min(1.0, value))


@dataclass(frozen=True)
class MemorySearchResult:
    entry: MemoryEntry
    score: float
    semantic_score: float
    lexical_score: float
    importance: float
    recency: float


def _ensure_utc(value: datetime) -> datetime:
    if value.tzinfo is None:
        value = value.replace(tzinfo=timezone.utc)
    return value.astimezone(timezone.utc)


def _validate_scoring_args(
    query: Any,
    *,
    limit: Any,
    min_score: Any,
    recency_half_life_days: Any,
) -> None:
    if not isinstance(query, str) or not query.strip():
        raise ValueError("query must be a non-empty string.")
    if isinstance(limit, bool) or not isinstance(limit, int) or limit < 1:
        raise ValueError("limit must be a positive integer.")
    if isinstance(min_score, bool) or not isinstance(min_score, (int, float)):
        raise ValueError("min_score must be a number.")
    if not math.isfinite(float(min_score)):
        raise ValueError("min_score must be finite.")
    if (
        isinstance(recency_half_life_days, bool)
        or not isinstance(recency_half_life_days, (int, float))
        or not math.isfinite(float(recency_half_life_days))
        or recency_half_life_days <= 0
    ):
        raise ValueError("recency_half_life_days must be a positive finite number.")


def _ensure_vector(vector: Any) -> list[float]:
    if not isinstance(vector, (list, tuple)) or not vector:
        raise ValueError("Embedding vectors must be non-empty sequences.")
    values: list[float] = []
    for item in vector:
        if (
            isinstance(item, bool)
            or not isinstance(item, (int, float))
            or not math.isfinite(float(item))
        ):
            raise ValueError("Embedding vector values must be finite numbers.")
        values.append(float(item))
    return values


def _ensure_sync_vector(vector: Any) -> list[float]:
    if inspect.isawaitable(vector):
        if inspect.iscoroutine(vector):
            vector.close()
        raise TypeError(
            "Embedding provider is asynchronous; use score_entries_async()."
        )
    return _ensure_vector(vector)


def _rank_with_semantic_scores(
    entries: list[MemoryEntry],
    query: str,
    semantic_scores: list[float],
    *,
    now: datetime | None,
    limit: int,
    min_score: float,
    recency_half_life_days: float,
) -> list[MemorySearchResult]:
    if len(entries) != len(semantic_scores):
        raise ValueError(
            "semantic_scores must contain exactly one score per entry."
        )
    reference = _ensure_utc(now) if now is not None else datetime.now(timezone.utc)
    query_tokens = list(dict.fromkeys(tokenize(query)))
    results: list[MemorySearchResult] = []
    for entry, raw_semantic in zip(entries, semantic_scores):
        if (
            isinstance(raw_semantic, bool)
            or not isinstance(raw_semantic, (int, float))
            or not math.isfinite(float(raw_semantic))
        ):
            raise ValueError("semantic scores must be finite numbers.")
        semantic = max(0.0, min(1.0, float(raw_semantic)))
        if query_tokens:
            content_tokens = set(tokenize(entry.content))
            lexical = len(content_tokens.intersection(query_tokens)) / len(query_tokens)
            if semantic <= 0.0 and lexical <= 0.0:
                continue
        else:
            lexical = 0.0
        age_seconds = max(
            0.0,
            (reference - _ensure_utc(entry.updated_at)).total_seconds(),
        )
        recency = 0.5 ** (
            (age_seconds / 86400.0) / float(recency_half_life_days)
        )
        score = (
            0.50 * semantic
            + 0.20 * lexical
            + 0.15 * entry.importance
            + 0.15 * recency
        )
        if score < float(min_score):
            continue
        results.append(
            MemorySearchResult(
                entry=entry,
                score=round(score, 6),
                semantic_score=round(semantic, 6),
                lexical_score=round(lexical, 6),
                importance=entry.importance,
                recency=round(recency, 6),
            )
        )
    results.sort(
        key=lambda item: (
            -item.score,
            -item.importance,
            -item.entry.updated_at.timestamp(),
            item.entry.memory_id,
        )
    )
    return results[:limit]


def rank_entries_with_semantic_scores(
    entries: list[MemoryEntry],
    query: str,
    semantic_scores: list[float],
    *,
    now: datetime | None = None,
    limit: int = 10,
    min_score: float = 0.0,
    recency_half_life_days: float = 30.0,
) -> list[MemorySearchResult]:
    """Rank entries using semantic scores produced by an external vector index."""
    _validate_scoring_args(
        query,
        limit=limit,
        min_score=min_score,
        recency_half_life_days=recency_half_life_days,
    )
    if not isinstance(entries, list) or any(
        not isinstance(entry, MemoryEntry) for entry in entries
    ):
        raise TypeError("entries must be a list of MemoryEntry instances.")
    if not isinstance(semantic_scores, (list, tuple)):
        raise TypeError("semantic_scores must be a list of numbers.")
    return _rank_with_semantic_scores(
        entries,
        query,
        list(semantic_scores),
        now=now,
        limit=limit,
        min_score=float(min_score),
        recency_half_life_days=float(recency_half_life_days),
    )


def _rank_with_vectors(
    entries: list[MemoryEntry],
    query: str,
    *,
    query_vector: list[float],
    content_vectors: list[list[float]],
    now: datetime | None,
    limit: int,
    min_score: float,
    recency_half_life_days: float,
) -> list[MemorySearchResult]:
    semantic_scores = [
        cosine_similarity(query_vector, content_vector)
        for content_vector in content_vectors
    ]
    return _rank_with_semantic_scores(
        entries,
        query,
        semantic_scores,
        now=now,
        limit=limit,
        min_score=min_score,
        recency_half_life_days=recency_half_life_days,
    )


def embed_text(embedder: EmbeddingProvider | None, text: str) -> list[float]:
    """Embed text synchronously; raises for async-only providers."""
    if not isinstance(text, str):
        raise TypeError("text must be a string.")
    provider = embedder if embedder is not None else HashingEmbedder()
    return _ensure_sync_vector(provider.embed(text))


async def embed_text_async(embedder: Any | None, text: str) -> list[float]:
    """Embed text asynchronously, supporting model-backed providers."""
    if not isinstance(text, str):
        raise TypeError("text must be a string.")
    provider = embedder if embedder is not None else HashingEmbedder()
    vectors = await _embed_many_async(provider, [text])
    return vectors[0]


def score_entries(
    entries: list[MemoryEntry],
    query: str,
    *,
    embedder: EmbeddingProvider | None = None,
    now: datetime | None = None,
    limit: int = 10,
    min_score: float = 0.0,
    recency_half_life_days: float = 30.0,
) -> list[MemorySearchResult]:
    """Rank candidate entries by semantic, lexical, importance and recency."""
    _validate_scoring_args(
        query,
        limit=limit,
        min_score=min_score,
        recency_half_life_days=recency_half_life_days,
    )
    provider = embedder if embedder is not None else HashingEmbedder()
    query_vector = _ensure_sync_vector(provider.embed(query))
    content_vectors = [
        _ensure_sync_vector(provider.embed(entry.content)) for entry in entries
    ]
    return _rank_with_vectors(
        entries,
        query,
        query_vector=query_vector,
        content_vectors=content_vectors,
        now=now,
        limit=limit,
        min_score=float(min_score),
        recency_half_life_days=float(recency_half_life_days),
    )


async def _embed_many_async(
    provider: Any,
    texts: Sequence[str],
) -> list[list[float]]:
    batch_method = getattr(provider, "embed_batch", None)
    if callable(batch_method):
        batch = batch_method(list(texts))
        if inspect.isawaitable(batch):
            batch = await batch
        if (
            not isinstance(batch, (list, tuple))
            or len(batch) != len(texts)
        ):
            raise ValueError(
                "Embedding provider returned an unexpected batch result count."
            )
        return [_ensure_vector(vector) for vector in batch]
    vectors: list[list[float]] = []
    for text in texts:
        result = provider.embed(text)
        if inspect.isawaitable(result):
            result = await result
        vectors.append(_ensure_vector(result))
    return vectors


async def score_entries_async(
    entries: list[MemoryEntry],
    query: str,
    *,
    embedder: Any | None = None,
    now: datetime | None = None,
    limit: int = 10,
    min_score: float = 0.0,
    recency_half_life_days: float = 30.0,
) -> list[MemorySearchResult]:
    """Async variant supporting model-backed embedding providers."""
    _validate_scoring_args(
        query,
        limit=limit,
        min_score=min_score,
        recency_half_life_days=recency_half_life_days,
    )
    provider = embedder if embedder is not None else HashingEmbedder()
    vectors = await _embed_many_async(
        provider,
        [query, *(entry.content for entry in entries)],
    )
    return _rank_with_vectors(
        entries,
        query,
        query_vector=vectors[0],
        content_vectors=vectors[1:],
        now=now,
        limit=limit,
        min_score=float(min_score),
        recency_half_life_days=float(recency_half_life_days),
    )
