from __future__ import annotations

import logging
import math
from datetime import datetime, timedelta, timezone
from typing import Any

from neeman.memory.models import MemoryEntry, MemoryGrant, MemoryKind, MemoryScope
from neeman.memory.retrieval import (
    MemorySearchResult,
    embed_text,
    embed_text_async,
)
from neeman.memory.storage import MemoryStorage


logger = logging.getLogger(__name__)


class MemoryManager:
    """High-level, scope-bound memory operations with lifecycle handling.

    All methods require the caller's scope and scope_id. There is no unscoped
    read or delete path. Expired memories are hidden from recall/list and can
    be physically removed with purge_expired().
    """

    def __init__(
        self,
        storage: MemoryStorage,
        embedder: Any | None = None,
        vector_index: Any | None = None,
    ) -> None:
        if not isinstance(storage, MemoryStorage):
            raise TypeError("storage must be a MemoryStorage instance.")
        if embedder is not None and not callable(getattr(embedder, "embed", None)):
            raise TypeError("embedder must expose an embed method.")
        if vector_index is not None:
            for method_name in ("upsert", "search", "delete"):
                if not callable(getattr(vector_index, method_name, None)):
                    raise TypeError(
                        "vector_index must provide callable upsert, search and delete methods."
                    )
        storage_index = getattr(storage, "vector_index", None)
        if (
            vector_index is not None
            and storage_index is not None
            and storage_index is not vector_index
        ):
            raise ValueError(
                "MemoryManager vector_index conflicts with storage.vector_index."
            )
        resolved_index = vector_index if vector_index is not None else storage_index
        self.storage = storage
        self.embedder = embedder
        self.vector_index = resolved_index
        if resolved_index is not None and storage_index is None:
            self.storage.vector_index = resolved_index

    @classmethod
    def from_env(cls, storage: MemoryStorage) -> "MemoryManager":
        """Build a manager from NEEMAN_EMBEDDING_* / NEEMAN_VECTOR_BACKEND."""
        import os

        from neeman.memory.embeddings import OpenAICompatibleEmbedder
        from neeman.memory.vector_index import build_vector_index_from_env

        embedder = (
            OpenAICompatibleEmbedder.from_env()
            if os.getenv("NEEMAN_EMBEDDING_MODEL")
            else None
        )
        return cls(
            storage,
            embedder=embedder,
            vector_index=build_vector_index_from_env(),
        )

    def _index_entry(
        self,
        entry: MemoryEntry,
        vector: list[float],
    ) -> None:
        self.vector_index.upsert(
            entry.memory_id,
            vector,
            scope=entry.scope.value,
            scope_id=entry.scope_id,
            kind=entry.kind.value,
            tags=entry.tags,
        )

    def _delete_index_best_effort(self, memory_id: str) -> None:
        if self.vector_index is None:
            return
        try:
            self.vector_index.delete(memory_id)
        except Exception as exc:
            logger.warning("Vector index delete failed: %s", exc)

    def _build_entry(
        self,
        content: str,
        *,
        scope: MemoryScope,
        scope_id: str,
        kind: MemoryKind,
        tags: list[str] | None,
        metadata: dict[str, Any] | None,
        importance: float,
        ttl_seconds: float | None,
        source_task_id: str | None,
        now: datetime | None = None,
    ) -> MemoryEntry:
        if not isinstance(content, str) or not content.strip():
            raise ValueError("Memory content cannot be empty.")
        if not isinstance(scope, MemoryScope):
            try:
                scope = MemoryScope(scope)
            except (ValueError, TypeError) as exc:
                raise ValueError(f"Invalid memory scope: {scope}") from exc
        if not isinstance(scope_id, str) or not scope_id.strip():
            raise ValueError("scope_id cannot be empty.")
        if not isinstance(kind, MemoryKind):
            try:
                kind = MemoryKind(kind)
            except (ValueError, TypeError) as exc:
                raise ValueError(f"Invalid memory kind: {kind}") from exc
        if ttl_seconds is not None and (
            isinstance(ttl_seconds, bool)
            or not isinstance(ttl_seconds, (int, float))
            or not math.isfinite(ttl_seconds)
            or ttl_seconds <= 0
        ):
            raise ValueError("ttl_seconds must be a positive finite number or None.")
        current = datetime.now(timezone.utc) if now is None else now
        if not isinstance(current, datetime) or current.tzinfo is None:
            raise ValueError("now must be a timezone-aware datetime.")
        expires_at = (
            current + timedelta(seconds=float(ttl_seconds))
            if ttl_seconds is not None
            else None
        )
        return MemoryEntry(
            content=content,
            kind=kind,
            scope=scope,
            scope_id=scope_id,
            tags=list(tags or []),
            metadata=dict(metadata or {}),
            importance=importance,
            source_task_id=source_task_id,
            created_at=current,
            updated_at=current,
            expires_at=expires_at,
        )

    def remember(
        self,
        content: str,
        *,
        scope: MemoryScope,
        scope_id: str,
        kind: MemoryKind = MemoryKind.SHORT_TERM,
        tags: list[str] | None = None,
        metadata: dict[str, Any] | None = None,
        importance: float = 0.5,
        ttl_seconds: float | None = None,
        source_task_id: str | None = None,
        task_id: str | None = None,
        now: datetime | None = None,
    ) -> MemoryEntry:
        entry = self._build_entry(
            content,
            scope=scope,
            scope_id=scope_id,
            kind=kind,
            tags=tags,
            metadata=metadata,
            importance=importance,
            ttl_seconds=ttl_seconds,
            source_task_id=source_task_id,
            now=now,
        )
        saved = self.storage.save(entry, task_id=task_id)
        if self.vector_index is not None:
            try:
                vector = embed_text(self.embedder, saved.content)
                self._index_entry(saved, vector)
            except Exception as exc:
                try:
                    self.storage.delete(
                        saved.memory_id,
                        scope=saved.scope,
                        scope_id=saved.scope_id,
                        task_id=task_id,
                    )
                except Exception:
                    pass
                raise RuntimeError(
                    f"Vector index upsert failed for memory {saved.memory_id}: {exc}"
                ) from exc
        return saved

    async def aremember(
        self,
        content: str,
        *,
        scope: MemoryScope,
        scope_id: str,
        kind: MemoryKind = MemoryKind.SHORT_TERM,
        tags: list[str] | None = None,
        metadata: dict[str, Any] | None = None,
        importance: float = 0.5,
        ttl_seconds: float | None = None,
        source_task_id: str | None = None,
        task_id: str | None = None,
    ) -> MemoryEntry:
        """Async memory write for async-only embedding providers."""
        entry = self._build_entry(
            content,
            scope=scope,
            scope_id=scope_id,
            kind=kind,
            tags=tags,
            metadata=metadata,
            importance=importance,
            ttl_seconds=ttl_seconds,
            source_task_id=source_task_id,
        )
        saved = self.storage.save(entry, task_id=task_id)
        if self.vector_index is not None:
            try:
                vector = await embed_text_async(self.embedder, saved.content)
                self._index_entry(saved, vector)
            except Exception as exc:
                try:
                    self.storage.delete(
                        saved.memory_id,
                        scope=saved.scope,
                        scope_id=saved.scope_id,
                        task_id=task_id,
                    )
                except Exception:
                    pass
                raise RuntimeError(
                    f"Vector index upsert failed for memory {saved.memory_id}: {exc}"
                ) from exc
        return saved

    def recall(
        self,
        memory_id: str,
        *,
        scope: MemoryScope,
        scope_id: str,
        now: datetime | None = None,
        task_id: str | None = None,
    ) -> MemoryEntry | None:
        return self.storage.get(
            memory_id,
            scope=scope,
            scope_id=scope_id,
            include_expired=False,
            now=now,
            task_id=task_id,
        )

    def list_memories(
        self,
        *,
        scope: MemoryScope,
        scope_id: str,
        kind: MemoryKind | None = None,
        include_expired: bool = False,
        now: datetime | None = None,
        limit: int = 100,
        task_id: str | None = None,
    ) -> list[MemoryEntry]:
        return self.storage.list_entries(
            scope=scope,
            scope_id=scope_id,
            kind=kind,
            include_expired=include_expired,
            now=now,
            limit=limit,
            task_id=task_id,
        )

    def forget(
        self,
        memory_id: str,
        *,
        scope: MemoryScope,
        scope_id: str,
        task_id: str | None = None,
    ) -> bool:
        deleted = self.storage.delete(
            memory_id,
            scope=scope,
            scope_id=scope_id,
            task_id=task_id,
        )
        if deleted:
            self._delete_index_best_effort(memory_id)
        return deleted

    def purge_expired(
        self,
        *,
        scope: MemoryScope,
        scope_id: str,
        now: datetime | None = None,
        task_id: str | None = None,
    ) -> int:
        expired_ids = (
            self.storage.list_expired_ids(
                scope=scope,
                scope_id=scope_id,
                now=now,
            )
            if self.vector_index is not None
            else []
        )
        removed = self.storage.purge_expired(
            scope=scope,
            scope_id=scope_id,
            now=now,
            task_id=task_id,
        )
        for memory_id in expired_ids:
            self._delete_index_best_effort(memory_id)
        return removed

    def search(
        self,
        query: str,
        *,
        scope: MemoryScope,
        scope_id: str,
        kind: MemoryKind | None = None,
        tags: list[str] | None = None,
        limit: int = 10,
        min_score: float = 0.0,
        embedder: Any | None = None,
        now: datetime | None = None,
        task_id: str | None = None,
    ) -> list[MemorySearchResult]:
        return self.storage.search(
            query,
            scope=scope,
            scope_id=scope_id,
            kind=kind,
            tags=tags,
            limit=limit,
            min_score=min_score,
            embedder=embedder if embedder is not None else self.embedder,
            now=now,
            task_id=task_id,
            vector_index=self.vector_index,
        )

    async def asearch(
        self,
        query: str,
        *,
        scope: MemoryScope,
        scope_id: str,
        kind: MemoryKind | None = None,
        tags: list[str] | None = None,
        limit: int = 10,
        min_score: float = 0.0,
        embedder: Any | None = None,
        now: datetime | None = None,
        task_id: str | None = None,
    ) -> list[MemorySearchResult]:
        return await self.storage.asearch(
            query,
            scope=scope,
            scope_id=scope_id,
            kind=kind,
            tags=tags,
            limit=limit,
            min_score=min_score,
            embedder=embedder if embedder is not None else self.embedder,
            now=now,
            task_id=task_id,
            vector_index=self.vector_index,
        )

    def grant_share(
        self,
        memory_id: str,
        *,
        owner_scope: MemoryScope,
        owner_scope_id: str,
        grantee_scope: MemoryScope,
        grantee_scope_id: str,
        granted_by: str,
        ttl_seconds: float | None = None,
        task_id: str | None = None,
    ) -> MemoryGrant | None:
        return self.storage.create_grant(
            memory_id,
            owner_scope=owner_scope,
            owner_scope_id=owner_scope_id,
            grantee_scope=grantee_scope,
            grantee_scope_id=grantee_scope_id,
            granted_by=granted_by,
            ttl_seconds=ttl_seconds,
            task_id=task_id,
        )

    def list_grants(
        self,
        *,
        owner_scope: MemoryScope,
        owner_scope_id: str,
        include_revoked: bool = False,
        task_id: str | None = None,
    ) -> list[MemoryGrant]:
        return self.storage.list_grants(
            owner_scope=owner_scope,
            owner_scope_id=owner_scope_id,
            include_revoked=include_revoked,
            task_id=task_id,
        )

    def revoke_share(
        self,
        grant_id: str,
        *,
        owner_scope: MemoryScope,
        owner_scope_id: str,
        task_id: str | None = None,
    ) -> bool:
        return self.storage.revoke_grant(
            grant_id,
            owner_scope=owner_scope,
            owner_scope_id=owner_scope_id,
            task_id=task_id,
        )

    def recall_shared(
        self,
        memory_id: str,
        *,
        grantee_scope: MemoryScope,
        grantee_scope_id: str,
        now: datetime | None = None,
        task_id: str | None = None,
    ) -> MemoryEntry | None:
        return self.storage.get_shared(
            memory_id,
            grantee_scope=grantee_scope,
            grantee_scope_id=grantee_scope_id,
            now=now,
            task_id=task_id,
        )

    def list_shared(
        self,
        *,
        grantee_scope: MemoryScope,
        grantee_scope_id: str,
        kind: MemoryKind | None = None,
        tags: list[str] | None = None,
        include_expired: bool = False,
        now: datetime | None = None,
        limit: int = 100,
        task_id: str | None = None,
    ) -> list[MemoryEntry]:
        return self.storage.list_shared(
            grantee_scope=grantee_scope,
            grantee_scope_id=grantee_scope_id,
            kind=kind,
            tags=tags,
            include_expired=include_expired,
            now=now,
            limit=limit,
            task_id=task_id,
        )

    def search_shared(
        self,
        query: str,
        *,
        grantee_scope: MemoryScope,
        grantee_scope_id: str,
        kind: MemoryKind | None = None,
        tags: list[str] | None = None,
        limit: int = 10,
        min_score: float = 0.0,
        embedder: Any | None = None,
        now: datetime | None = None,
        task_id: str | None = None,
    ) -> list[MemorySearchResult]:
        return self.storage.search_shared(
            query,
            grantee_scope=grantee_scope,
            grantee_scope_id=grantee_scope_id,
            kind=kind,
            tags=tags,
            limit=limit,
            min_score=min_score,
            embedder=embedder if embedder is not None else self.embedder,
            now=now,
            task_id=task_id,
        )

    async def asearch_shared(
        self,
        query: str,
        *,
        grantee_scope: MemoryScope,
        grantee_scope_id: str,
        kind: MemoryKind | None = None,
        tags: list[str] | None = None,
        limit: int = 10,
        min_score: float = 0.0,
        embedder: Any | None = None,
        now: datetime | None = None,
        task_id: str | None = None,
    ) -> list[MemorySearchResult]:
        return await self.storage.asearch_shared(
            query,
            grantee_scope=grantee_scope,
            grantee_scope_id=grantee_scope_id,
            kind=kind,
            tags=tags,
            limit=limit,
            min_score=min_score,
            embedder=embedder if embedder is not None else self.embedder,
            now=now,
            task_id=task_id,
        )

    def close(self) -> None:
        self.storage.close()
