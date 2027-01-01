from __future__ import annotations

import asyncio
import base64
import json
import math
import os
import sqlite3
from datetime import datetime, timedelta, timezone
from pathlib import Path
from threading import RLock
from typing import Any

from neeman.logging.redactor import SecretRedactor
from neeman.security.kms import resolve_key_from_provider
from neeman.memory.models import MemoryEntry, MemoryGrant, MemoryKind, MemoryScope
from neeman.memory.retrieval import (
    MemorySearchResult,
    embed_text,
    embed_text_async,
    rank_entries_with_semantic_scores,
    score_entries,
    score_entries_async,
)

MEMORY_AAD = b"NEEMAN_MEMORY_STORAGE_V1"


def _ensure_utc(value: datetime) -> datetime:
    if value.tzinfo is None:
        value = value.replace(tzinfo=timezone.utc)
    return value.astimezone(timezone.utc)


class MemoryStorage:
    """Scoped SQLite persistence for agent memory.

    Every read, write, retrieval and forget operation requires an explicit
    scope and scope_id and records an audit event. Entry payloads are redacted
    before persistence and can be encrypted at rest with AES-256-GCM using
    NEEMAN_MEMORY_KEY / NEEMAN_REQUIRE_MEMORY_ENCRYPTION.
    """

    def __init__(
        self,
        db_path: str | Path,
        redactor: SecretRedactor | None = None,
        encryption_key: str | bytes | None = None,
        require_encryption: bool | None = None,
        vector_index: Any | None = None,
        key_provider: Any | None = None,
    ) -> None:
        self.db_path = str(db_path)
        if redactor is not None and not isinstance(redactor, SecretRedactor):
            raise TypeError("redactor must be a SecretRedactor instance.")
        if encryption_key is not None and key_provider is not None:
            raise ValueError(
                "Specify either encryption_key or key_provider, not both."
            )
        if vector_index is not None:
            for method_name in ("upsert", "search", "delete"):
                if not callable(getattr(vector_index, method_name, None)):
                    raise TypeError(
                        "vector_index must provide callable upsert, search and delete methods."
                    )
        self.vector_index = vector_index
        self.redactor = redactor
        configured_key = (
            encryption_key
            if encryption_key is not None
            else (
                resolve_key_from_provider(key_provider, "memory")
                if key_provider is not None
                else os.getenv("NEEMAN_MEMORY_KEY")
            )
        )
        self._encryption_key = (
            self._decode_key(configured_key) if configured_key else None
        )
        must_encrypt = (
            os.getenv("NEEMAN_REQUIRE_MEMORY_ENCRYPTION", "false").lower() == "true"
            if require_encryption is None
            else require_encryption
        )
        if not isinstance(must_encrypt, bool):
            raise TypeError("require_encryption must be a boolean.")
        if must_encrypt and self._encryption_key is None:
            raise RuntimeError(
                "Memory encryption is required but NEEMAN_MEMORY_KEY is not configured."
            )
        self.encryption_enabled = self._encryption_key is not None
        if self.db_path != ":memory:":
            Path(self.db_path).parent.mkdir(parents=True, exist_ok=True)
        self._lock = RLock()
        self._connection = sqlite3.connect(
            self.db_path,
            timeout=10.0,
            check_same_thread=False,
        )
        self._connection.row_factory = sqlite3.Row
        if self.db_path != ":memory:":
            self._connection.execute("PRAGMA journal_mode=WAL")
        self._connection.execute(
            """
            CREATE TABLE IF NOT EXISTS memory_entries (
                memory_id TEXT PRIMARY KEY,
                kind TEXT NOT NULL,
                scope TEXT NOT NULL,
                scope_id TEXT NOT NULL,
                created_at TEXT NOT NULL,
                updated_at TEXT NOT NULL,
                expires_at TEXT,
                source_task_id TEXT,
                payload TEXT NOT NULL
            )
            """
        )
        self._connection.execute(
            "CREATE INDEX IF NOT EXISTS idx_memory_scope "
            "ON memory_entries(scope, scope_id, kind, updated_at)"
        )
        self._connection.execute(
            """
            CREATE TABLE IF NOT EXISTS memory_events (
                event_id INTEGER PRIMARY KEY AUTOINCREMENT,
                occurred_at TEXT NOT NULL,
                action TEXT NOT NULL,
                outcome TEXT NOT NULL,
                memory_id TEXT,
                scope TEXT,
                scope_id TEXT,
                kind TEXT,
                task_id TEXT,
                detail TEXT
            )
            """
        )
        self._connection.execute(
            "CREATE INDEX IF NOT EXISTS idx_memory_events_scope "
            "ON memory_events(scope, scope_id, event_id)"
        )
        self._connection.execute(
            """
            CREATE TABLE IF NOT EXISTS memory_grants (
                grant_id TEXT PRIMARY KEY,
                memory_id TEXT NOT NULL,
                owner_scope TEXT NOT NULL,
                owner_scope_id TEXT NOT NULL,
                grantee_scope TEXT NOT NULL,
                grantee_scope_id TEXT NOT NULL,
                permission TEXT NOT NULL,
                granted_by TEXT NOT NULL,
                created_at TEXT NOT NULL,
                expires_at TEXT,
                revoked_at TEXT
            )
            """
        )
        self._connection.execute(
            "CREATE INDEX IF NOT EXISTS idx_memory_grants_grantee "
            "ON memory_grants(memory_id, grantee_scope, grantee_scope_id)"
        )
        self._connection.commit()

    @staticmethod
    def _decode_key(key: str | bytes) -> bytes:
        raw = key.encode("utf-8") if isinstance(key, str) else key
        try:
            padded = raw + b"=" * (-len(raw) % 4)
            decoded = base64.b64decode(padded, altchars=b"-_", validate=True)
        except Exception as exc:
            raise ValueError(
                "Memory key must be URL-safe base64 encoding of 32 random bytes."
            ) from exc
        if len(decoded) != 32:
            raise ValueError("Memory key must decode to exactly 32 bytes.")
        return decoded

    def _encode_payload(self, data: dict[str, Any]) -> str:
        payload = json.dumps(data, ensure_ascii=False)
        if self._encryption_key is None:
            return payload
        from cryptography.hazmat.primitives.ciphers.aead import AESGCM

        nonce = os.urandom(12)
        encrypted = AESGCM(self._encryption_key).encrypt(
            nonce, payload.encode("utf-8"), MEMORY_AAD
        )
        return "enc:v1:" + base64.urlsafe_b64encode(nonce + encrypted).decode("ascii")

    def _decode_payload(self, stored: str) -> dict[str, Any]:
        payload = stored
        if stored.startswith("enc:v1:"):
            if self._encryption_key is None:
                raise RuntimeError(
                    "This memory record is encrypted; configure NEEMAN_MEMORY_KEY to read it."
                )
            from cryptography.hazmat.primitives.ciphers.aead import AESGCM

            blob = base64.urlsafe_b64decode(stored[7:].encode("ascii"))
            try:
                clear = AESGCM(self._encryption_key).decrypt(
                    blob[:12], blob[12:], MEMORY_AAD
                )
            except Exception as exc:
                raise RuntimeError(
                    "Memory storage authentication failed; wrong key or corrupted data."
                ) from exc
            payload = clear.decode("utf-8")
        data = json.loads(payload)
        if not isinstance(data, dict):
            raise RuntimeError("Stored memory payload is invalid.")
        return data

    @staticmethod
    def _validate_scope(scope: MemoryScope, scope_id: str) -> tuple[MemoryScope, str]:
        if not isinstance(scope, MemoryScope):
            try:
                scope = MemoryScope(scope)
            except (ValueError, TypeError) as exc:
                raise ValueError(f"Invalid memory scope: {scope}") from exc
        if not isinstance(scope_id, str) or not scope_id.strip():
            raise ValueError("scope_id cannot be empty.")
        return scope, scope_id

    def _insert_event(
        self,
        action: str,
        outcome: str,
        *,
        scope: MemoryScope,
        scope_id: str,
        memory_id: str | None = None,
        kind: str | None = None,
        task_id: str | None = None,
        detail: str | None = None,
    ) -> None:
        safe_detail = (
            self.redactor.redact_text(detail)
            if self.redactor is not None and detail is not None
            else detail
        )
        self._connection.execute(
            """
            INSERT INTO memory_events(
                occurred_at, action, outcome, memory_id, scope, scope_id,
                kind, task_id, detail
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                datetime.now(timezone.utc).isoformat(),
                action,
                outcome,
                memory_id,
                scope.value,
                scope_id,
                kind,
                task_id,
                safe_detail,
            ),
        )

    def save(
        self,
        entry: MemoryEntry,
        *,
        task_id: str | None = None,
        detail: str | None = None,
    ) -> MemoryEntry:
        if not isinstance(entry, MemoryEntry):
            raise TypeError("Expected a MemoryEntry instance.")
        data = entry.to_dict()
        if self.redactor is not None:
            data = self.redactor.redact(data)
        sanitized = MemoryEntry.from_dict(data)
        payload = self._encode_payload(sanitized.to_dict())
        with self._lock, self._connection:
            self._connection.execute(
                """
                INSERT INTO memory_entries(
                    memory_id, kind, scope, scope_id, created_at, updated_at,
                    expires_at, source_task_id, payload
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
                ON CONFLICT(memory_id) DO UPDATE SET
                    kind=excluded.kind,
                    scope=excluded.scope,
                    scope_id=excluded.scope_id,
                    updated_at=excluded.updated_at,
                    expires_at=excluded.expires_at,
                    source_task_id=excluded.source_task_id,
                    payload=excluded.payload
                """,
                (
                    sanitized.memory_id,
                    sanitized.kind.value,
                    sanitized.scope.value,
                    sanitized.scope_id,
                    sanitized.created_at.isoformat(),
                    sanitized.updated_at.isoformat(),
                    sanitized.expires_at.isoformat() if sanitized.expires_at else None,
                    sanitized.source_task_id,
                    payload,
                ),
            )
            self._insert_event(
                "write",
                "success",
                scope=sanitized.scope,
                scope_id=sanitized.scope_id,
                memory_id=sanitized.memory_id,
                kind=sanitized.kind.value,
                task_id=task_id,
                detail=detail,
            )
        return sanitized

    def get(
        self,
        memory_id: str,
        *,
        scope: MemoryScope,
        scope_id: str,
        include_expired: bool = True,
        now: datetime | None = None,
        task_id: str | None = None,
    ) -> MemoryEntry | None:
        if not isinstance(memory_id, str) or not memory_id.strip():
            raise ValueError("memory_id cannot be empty.")
        scope, scope_id = self._validate_scope(scope, scope_id)
        reference = _ensure_utc(now) if now is not None else datetime.now(timezone.utc)
        with self._lock, self._connection:
            row = self._connection.execute(
                "SELECT memory_id, payload FROM memory_entries "
                "WHERE memory_id = ? AND scope = ? AND scope_id = ?",
                (memory_id, scope.value, scope_id),
            ).fetchone()
            if row is None:
                exists = self._connection.execute(
                    "SELECT 1 FROM memory_entries WHERE memory_id = ?",
                    (memory_id,),
                ).fetchone()
                self._insert_event(
                    "read",
                    "denied" if exists is not None else "not_found",
                    scope=scope,
                    scope_id=scope_id,
                    memory_id=memory_id,
                    task_id=task_id,
                )
                return None
            entry = MemoryEntry.from_dict(self._decode_payload(row["payload"]))
            if entry.scope is not scope or entry.scope_id != scope_id:
                self._insert_event(
                    "read",
                    "denied",
                    scope=scope,
                    scope_id=scope_id,
                    memory_id=memory_id,
                    task_id=task_id,
                )
                return None
            if not include_expired and entry.is_expired(reference):
                self._insert_event(
                    "read",
                    "expired",
                    scope=scope,
                    scope_id=scope_id,
                    memory_id=memory_id,
                    kind=entry.kind.value,
                    task_id=task_id,
                )
                return None
            self._insert_event(
                "read",
                "success",
                scope=scope,
                scope_id=scope_id,
                memory_id=memory_id,
                kind=entry.kind.value,
                task_id=task_id,
            )
            return entry

    def _load_scope_entries(
        self,
        *,
        scope: MemoryScope,
        scope_id: str,
        kind: MemoryKind | None,
        include_expired: bool,
        timezone_aware_now: datetime,
        sql_limit: int,
    ) -> list[MemoryEntry]:
        clauses = ["scope = ?", "scope_id = ?"]
        parameters: list[Any] = [scope.value, scope_id]
        if kind is not None:
            clauses.append("kind = ?")
            parameters.append(kind.value)
        if not include_expired:
            clauses.append("(expires_at IS NULL OR expires_at > ?)")
            parameters.append(timezone_aware_now.isoformat())
        parameters.append(sql_limit)
        query = (
            "SELECT payload FROM memory_entries WHERE "
            + " AND ".join(clauses)
            + " ORDER BY updated_at DESC, memory_id LIMIT ?"
        )
        with self._lock:
            rows = self._connection.execute(query, parameters).fetchall()
        entries = [
            MemoryEntry.from_dict(self._decode_payload(row["payload"]))
            for row in rows
        ]
        return [
            entry for entry in entries
            if entry.scope is scope and entry.scope_id == scope_id
        ]

    def list_entries(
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
        scope, scope_id = self._validate_scope(scope, scope_id)
        if isinstance(limit, bool) or not isinstance(limit, int) or limit < 1:
            raise ValueError("limit must be a positive integer.")
        if kind is not None and not isinstance(kind, MemoryKind):
            try:
                kind = MemoryKind(kind)
            except (ValueError, TypeError) as exc:
                raise ValueError(f"Invalid memory kind: {kind}") from exc
        reference = _ensure_utc(now) if now is not None else datetime.now(timezone.utc)
        entries = self._load_scope_entries(
            scope=scope,
            scope_id=scope_id,
            kind=kind,
            include_expired=include_expired,
            timezone_aware_now=reference,
            sql_limit=limit,
        )
        entries = entries[:limit]
        with self._lock, self._connection:
            self._insert_event(
                "retrieve",
                "success",
                scope=scope,
                scope_id=scope_id,
                kind=kind.value if kind is not None else None,
                task_id=task_id,
                detail=f"count={len(entries)}",
            )
        return entries

    def _validate_search_request(
        self,
        query: str,
        *,
        scope: MemoryScope,
        scope_id: str,
        kind: MemoryKind | None,
        tags: list[str] | None,
        limit: int,
        now: datetime | None,
    ) -> tuple[MemoryScope, str, datetime, MemoryKind | None]:
        if not isinstance(query, str) or not query.strip():
            raise ValueError("query must be a non-empty string.")
        scope, scope_id = self._validate_scope(scope, scope_id)
        if isinstance(limit, bool) or not isinstance(limit, int) or limit < 1:
            raise ValueError("limit must be a positive integer.")
        if kind is not None and not isinstance(kind, MemoryKind):
            try:
                kind = MemoryKind(kind)
            except (ValueError, TypeError) as exc:
                raise ValueError(f"Invalid memory kind: {kind}") from exc
        if tags is not None:
            if not isinstance(tags, list) or any(
                not isinstance(tag, str) or not tag.strip() for tag in tags
            ):
                raise ValueError("tags must be a list of non-empty strings.")
        reference = _ensure_utc(now) if now is not None else datetime.now(timezone.utc)
        return scope, scope_id, reference, kind

    def _load_entries_by_ids(
        self,
        memory_ids: list[str],
        *,
        scope: MemoryScope,
        scope_id: str,
        kind: MemoryKind | None,
        tags: list[str] | None,
        reference: datetime,
    ) -> list[MemoryEntry]:
        unique_ids = list(dict.fromkeys(memory_ids))
        if not unique_ids:
            return []
        placeholders = ",".join("?" for _ in unique_ids)
        parameters: list[Any] = [scope.value, scope_id, *unique_ids]
        query = (
            "SELECT payload FROM memory_entries WHERE scope = ? AND scope_id = ? "
            f"AND memory_id IN ({placeholders})"
        )
        if kind is not None:
            query += " AND kind = ?"
            parameters.append(kind.value)
        query += " AND (expires_at IS NULL OR expires_at > ?)"
        parameters.append(reference.isoformat())
        with self._lock:
            rows = self._connection.execute(query, parameters).fetchall()
        wanted = set(tags) if tags else None
        entries: list[MemoryEntry] = []
        for row in rows:
            entry = MemoryEntry.from_dict(self._decode_payload(row["payload"]))
            if entry.scope is not scope or entry.scope_id != scope_id:
                continue
            if entry.is_expired(reference):
                continue
            if wanted is not None and not wanted.intersection(entry.tags):
                continue
            entries.append(entry)
        return entries

    def _vector_search_results(
        self,
        index: Any,
        query: str,
        query_vector: list[float],
        *,
        scope: MemoryScope,
        scope_id: str,
        kind: MemoryKind | None,
        tags: list[str] | None,
        reference: datetime,
        limit: int,
        min_score: float,
    ) -> list[MemorySearchResult]:
        raw_hits = index.search(
            query_vector,
            scope=scope.value,
            scope_id=scope_id,
            kind=kind.value if kind is not None else None,
            tags=tags,
            limit=min(1000, max(limit * 20, 200)),
        )
        if raw_hits is None:
            return []
        scores: dict[str, float] = {}
        for hit in raw_hits:
            memory_id = getattr(hit, "memory_id", None)
            score = getattr(hit, "score", None)
            if not isinstance(memory_id, str) or not memory_id.strip():
                continue
            if (
                isinstance(score, bool)
                or not isinstance(score, (int, float))
                or not math.isfinite(float(score))
            ):
                continue
            scores[memory_id] = max(scores.get(memory_id, 0.0), float(score))
        entries = self._load_entries_by_ids(
            list(scores),
            scope=scope,
            scope_id=scope_id,
            kind=kind,
            tags=tags,
            reference=reference,
        )
        return rank_entries_with_semantic_scores(
            entries,
            query,
            [scores[entry.memory_id] for entry in entries],
            now=reference,
            limit=limit,
            min_score=min_score,
        )

    def _search_candidates(
        self,
        query: str,
        *,
        scope: MemoryScope,
        scope_id: str,
        kind: MemoryKind | None,
        tags: list[str] | None,
        limit: int,
        now: datetime | None,
    ) -> tuple[MemoryScope, str, datetime, MemoryKind | None, list[MemoryEntry]]:
        scope, scope_id, reference, kind = self._validate_search_request(
            query,
            scope=scope,
            scope_id=scope_id,
            kind=kind,
            tags=tags,
            limit=limit,
            now=now,
        )
        candidate_limit = min(1000, max(limit * 20, 200))
        entries = self._load_scope_entries(
            scope=scope,
            scope_id=scope_id,
            kind=kind,
            include_expired=False,
            timezone_aware_now=reference,
            sql_limit=candidate_limit,
        )
        if tags:
            wanted = set(tags)
            entries = [
                entry for entry in entries if wanted.intersection(entry.tags)
            ]
        return scope, scope_id, reference, kind, entries

    def _record_search_event(
        self,
        action: str,
        *,
        scope: MemoryScope,
        scope_id: str,
        kind: MemoryKind | None,
        task_id: str | None,
        results: list[MemorySearchResult],
    ) -> None:
        with self._lock, self._connection:
            top_score = results[0].score if results else 0.0
            self._insert_event(
                action,
                "success",
                scope=scope,
                scope_id=scope_id,
                kind=kind.value if kind is not None else None,
                task_id=task_id,
                detail=f"count={len(results)};top_score={top_score:.3f}",
            )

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
        vector_index: Any | None = None,
    ) -> list[MemorySearchResult]:
        index = vector_index if vector_index is not None else self.vector_index
        if index is not None:
            scope, scope_id, reference, kind = self._validate_search_request(
                query,
                scope=scope,
                scope_id=scope_id,
                kind=kind,
                tags=tags,
                limit=limit,
                now=now,
            )
            results = self._vector_search_results(
                index,
                query,
                embed_text(embedder, query),
                scope=scope,
                scope_id=scope_id,
                kind=kind,
                tags=tags,
                reference=reference,
                limit=limit,
                min_score=min_score,
            )
        else:
            scope, scope_id, reference, kind, entries = self._search_candidates(
                query,
                scope=scope,
                scope_id=scope_id,
                kind=kind,
                tags=tags,
                limit=limit,
                now=now,
            )
            results = score_entries(
                entries,
                query,
                embedder=embedder,
                now=reference,
                limit=limit,
                min_score=min_score,
            )
        self._record_search_event(
            "search",
            scope=scope,
            scope_id=scope_id,
            kind=kind,
            task_id=task_id,
            results=results,
        )
        return results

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
        vector_index: Any | None = None,
    ) -> list[MemorySearchResult]:
        index = vector_index if vector_index is not None else self.vector_index
        if index is not None:
            scope, scope_id, reference, kind = self._validate_search_request(
                query,
                scope=scope,
                scope_id=scope_id,
                kind=kind,
                tags=tags,
                limit=limit,
                now=now,
            )
            query_vector = await embed_text_async(embedder, query)
            raw_hits = await asyncio.to_thread(
                index.search,
                query_vector,
                scope=scope.value,
                scope_id=scope_id,
                kind=kind.value if kind is not None else None,
                tags=tags,
                limit=min(1000, max(limit * 20, 200)),
            )
            scores: dict[str, float] = {}
            for hit in raw_hits or []:
                memory_id = getattr(hit, "memory_id", None)
                score = getattr(hit, "score", None)
                if not isinstance(memory_id, str) or not memory_id.strip():
                    continue
                if (
                    isinstance(score, bool)
                    or not isinstance(score, (int, float))
                    or not math.isfinite(float(score))
                ):
                    continue
                scores[memory_id] = max(scores.get(memory_id, 0.0), float(score))
            entries = self._load_entries_by_ids(
                list(scores),
                scope=scope,
                scope_id=scope_id,
                kind=kind,
                tags=tags,
                reference=reference,
            )
            results = rank_entries_with_semantic_scores(
                entries,
                query,
                [scores[entry.memory_id] for entry in entries],
                now=reference,
                limit=limit,
                min_score=min_score,
            )
        else:
            scope, scope_id, reference, kind, entries = self._search_candidates(
                query,
                scope=scope,
                scope_id=scope_id,
                kind=kind,
                tags=tags,
                limit=limit,
                now=now,
            )
            results = await score_entries_async(
                entries,
                query,
                embedder=embedder,
                now=reference,
                limit=limit,
                min_score=min_score,
            )
        self._record_search_event(
            "search",
            scope=scope,
            scope_id=scope_id,
            kind=kind,
            task_id=task_id,
            results=results,
        )
        return results

    def _load_shared_entries(
        self,
        *,
        grantee_scope: MemoryScope,
        grantee_scope_id: str,
        kind: MemoryKind | None,
        tags: list[str] | None,
        include_expired: bool,
        reference: datetime,
        sql_limit: int,
    ) -> list[MemoryEntry]:
        clauses = [
            "g.grantee_scope = ?",
            "g.grantee_scope_id = ?",
            "g.revoked_at IS NULL",
            "(g.expires_at IS NULL OR g.expires_at > ?)",
            "e.scope = g.owner_scope",
            "e.scope_id = g.owner_scope_id",
        ]
        parameters: list[Any] = [
            grantee_scope.value,
            grantee_scope_id,
            reference.isoformat(),
        ]
        if kind is not None:
            clauses.append("e.kind = ?")
            parameters.append(kind.value)
        if not include_expired:
            clauses.append("(e.expires_at IS NULL OR e.expires_at > ?)")
            parameters.append(reference.isoformat())
        parameters.append(sql_limit)
        query = (
            "SELECT e.memory_id, e.payload, g.owner_scope, g.owner_scope_id "
            "FROM memory_grants g JOIN memory_entries e "
            "ON e.memory_id = g.memory_id WHERE "
            + " AND ".join(clauses)
            + " ORDER BY e.updated_at DESC, e.memory_id LIMIT ?"
        )
        with self._lock:
            rows = self._connection.execute(query, parameters).fetchall()
        wanted = set(tags) if tags else None
        entries: list[MemoryEntry] = []
        seen: set[str] = set()
        for row in rows:
            memory_id = row["memory_id"]
            if memory_id in seen:
                continue
            entry = MemoryEntry.from_dict(self._decode_payload(row["payload"]))
            if (
                entry.scope.value != row["owner_scope"]
                or entry.scope_id != row["owner_scope_id"]
            ):
                continue
            if not include_expired and entry.is_expired(reference):
                continue
            if wanted is not None and not wanted.intersection(entry.tags):
                continue
            seen.add(memory_id)
            entries.append(entry)
        return entries[:sql_limit]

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
        grantee_scope, grantee_scope_id = self._validate_scope(
            grantee_scope, grantee_scope_id
        )
        if isinstance(limit, bool) or not isinstance(limit, int) or limit < 1:
            raise ValueError("limit must be a positive integer.")
        if kind is not None and not isinstance(kind, MemoryKind):
            try:
                kind = MemoryKind(kind)
            except (ValueError, TypeError) as exc:
                raise ValueError(f"Invalid memory kind: {kind}") from exc
        if tags is not None:
            if not isinstance(tags, list) or any(
                not isinstance(tag, str) or not tag.strip() for tag in tags
            ):
                raise ValueError("tags must be a list of non-empty strings.")
        reference = _ensure_utc(now) if now is not None else datetime.now(timezone.utc)
        entries = self._load_shared_entries(
            grantee_scope=grantee_scope,
            grantee_scope_id=grantee_scope_id,
            kind=kind,
            tags=tags,
            include_expired=include_expired,
            reference=reference,
            sql_limit=limit,
        )
        with self._lock, self._connection:
            self._insert_event(
                "retrieve_shared",
                "success",
                scope=grantee_scope,
                scope_id=grantee_scope_id,
                kind=kind.value if kind is not None else None,
                task_id=task_id,
                detail=f"count={len(entries)}",
            )
        return entries

    def _shared_search_candidates(
        self,
        query: str,
        *,
        grantee_scope: MemoryScope,
        grantee_scope_id: str,
        kind: MemoryKind | None,
        tags: list[str] | None,
        limit: int,
        now: datetime | None,
    ) -> tuple[MemoryScope, str, datetime, MemoryKind | None, list[MemoryEntry]]:
        if not isinstance(query, str) or not query.strip():
            raise ValueError("query must be a non-empty string.")
        grantee_scope, grantee_scope_id = self._validate_scope(
            grantee_scope, grantee_scope_id
        )
        if isinstance(limit, bool) or not isinstance(limit, int) or limit < 1:
            raise ValueError("limit must be a positive integer.")
        if kind is not None and not isinstance(kind, MemoryKind):
            try:
                kind = MemoryKind(kind)
            except (ValueError, TypeError) as exc:
                raise ValueError(f"Invalid memory kind: {kind}") from exc
        if tags is not None:
            if not isinstance(tags, list) or any(
                not isinstance(tag, str) or not tag.strip() for tag in tags
            ):
                raise ValueError("tags must be a list of non-empty strings.")
        reference = _ensure_utc(now) if now is not None else datetime.now(timezone.utc)
        candidate_limit = min(1000, max(limit * 20, 200))
        entries = self._load_shared_entries(
            grantee_scope=grantee_scope,
            grantee_scope_id=grantee_scope_id,
            kind=kind,
            tags=tags,
            include_expired=False,
            reference=reference,
            sql_limit=candidate_limit,
        )
        return grantee_scope, grantee_scope_id, reference, kind, entries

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
        (
            grantee_scope,
            grantee_scope_id,
            reference,
            kind,
            entries,
        ) = self._shared_search_candidates(
            query,
            grantee_scope=grantee_scope,
            grantee_scope_id=grantee_scope_id,
            kind=kind,
            tags=tags,
            limit=limit,
            now=now,
        )
        results = score_entries(
            entries,
            query,
            embedder=embedder,
            now=reference,
            limit=limit,
            min_score=min_score,
        )
        self._record_search_event(
            "search_shared",
            scope=grantee_scope,
            scope_id=grantee_scope_id,
            kind=kind,
            task_id=task_id,
            results=results,
        )
        return results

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
        (
            grantee_scope,
            grantee_scope_id,
            reference,
            kind,
            entries,
        ) = self._shared_search_candidates(
            query,
            grantee_scope=grantee_scope,
            grantee_scope_id=grantee_scope_id,
            kind=kind,
            tags=tags,
            limit=limit,
            now=now,
        )
        results = await score_entries_async(
            entries,
            query,
            embedder=embedder,
            now=reference,
            limit=limit,
            min_score=min_score,
        )
        self._record_search_event(
            "search_shared",
            scope=grantee_scope,
            scope_id=grantee_scope_id,
            kind=kind,
            task_id=task_id,
            results=results,
        )
        return results

    def create_grant(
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
        if not isinstance(memory_id, str) or not memory_id.strip():
            raise ValueError("memory_id cannot be empty.")
        owner_scope, owner_scope_id = self._validate_scope(owner_scope, owner_scope_id)
        grantee_scope, grantee_scope_id = self._validate_scope(
            grantee_scope, grantee_scope_id
        )
        if not isinstance(granted_by, str) or not granted_by.strip():
            raise ValueError("granted_by cannot be empty.")
        if ttl_seconds is not None and (
            isinstance(ttl_seconds, bool)
            or not isinstance(ttl_seconds, (int, float))
            or not math.isfinite(float(ttl_seconds))
            or ttl_seconds <= 0
        ):
            raise ValueError("ttl_seconds must be a positive number or None.")
        now = datetime.now(timezone.utc)
        grant = MemoryGrant(
            memory_id=memory_id,
            owner_scope=owner_scope,
            owner_scope_id=owner_scope_id,
            grantee_scope=grantee_scope,
            grantee_scope_id=grantee_scope_id,
            granted_by=granted_by,
            created_at=now,
            expires_at=(
                now + timedelta(seconds=float(ttl_seconds))
                if ttl_seconds is not None
                else None
            ),
        )
        with self._lock, self._connection:
            owned = self._connection.execute(
                "SELECT 1 FROM memory_entries "
                "WHERE memory_id = ? AND scope = ? AND scope_id = ?",
                (memory_id, owner_scope.value, owner_scope_id),
            ).fetchone()
            if owned is None:
                exists = self._connection.execute(
                    "SELECT 1 FROM memory_entries WHERE memory_id = ?",
                    (memory_id,),
                ).fetchone()
                self._insert_event(
                    "share",
                    "denied" if exists is not None else "not_found",
                    scope=owner_scope,
                    scope_id=owner_scope_id,
                    memory_id=memory_id,
                    task_id=task_id,
                    detail=f"grantee={grantee_scope.value}:{grantee_scope_id}",
                )
                return None
            self._connection.execute(
                """
                INSERT INTO memory_grants(
                    grant_id, memory_id, owner_scope, owner_scope_id,
                    grantee_scope, grantee_scope_id, permission, granted_by,
                    created_at, expires_at, revoked_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    grant.grant_id,
                    grant.memory_id,
                    grant.owner_scope.value,
                    grant.owner_scope_id,
                    grant.grantee_scope.value,
                    grant.grantee_scope_id,
                    grant.permission,
                    grant.granted_by,
                    grant.created_at.isoformat(),
                    grant.expires_at.isoformat() if grant.expires_at else None,
                    None,
                ),
            )
            self._insert_event(
                "share",
                "success",
                scope=owner_scope,
                scope_id=owner_scope_id,
                memory_id=memory_id,
                task_id=task_id,
                detail=(
                    f"grant_id={grant.grant_id};"
                    f"grantee={grantee_scope.value}:{grantee_scope_id}"
                ),
            )
        return grant

    def list_grants(
        self,
        *,
        owner_scope: MemoryScope,
        owner_scope_id: str,
        include_revoked: bool = False,
        task_id: str | None = None,
    ) -> list[MemoryGrant]:
        owner_scope, owner_scope_id = self._validate_scope(owner_scope, owner_scope_id)
        query = (
            "SELECT * FROM memory_grants WHERE owner_scope = ? AND owner_scope_id = ?"
        )
        parameters: list[Any] = [owner_scope.value, owner_scope_id]
        if not include_revoked:
            query += " AND revoked_at IS NULL"
        query += " ORDER BY created_at ASC, grant_id ASC"
        with self._lock, self._connection:
            rows = self._connection.execute(query, parameters).fetchall()
            grants = [MemoryGrant.from_row(row) for row in rows]
            self._insert_event(
                "list_grants",
                "success",
                scope=owner_scope,
                scope_id=owner_scope_id,
                task_id=task_id,
                detail=f"count={len(grants)}",
            )
        return grants

    def revoke_grant(
        self,
        grant_id: str,
        *,
        owner_scope: MemoryScope,
        owner_scope_id: str,
        task_id: str | None = None,
    ) -> bool:
        if not isinstance(grant_id, str) or not grant_id.strip():
            raise ValueError("grant_id cannot be empty.")
        owner_scope, owner_scope_id = self._validate_scope(owner_scope, owner_scope_id)
        now = datetime.now(timezone.utc).isoformat()
        with self._lock, self._connection:
            cursor = self._connection.execute(
                "UPDATE memory_grants SET revoked_at = ? "
                "WHERE grant_id = ? AND owner_scope = ? AND owner_scope_id = ? "
                "AND revoked_at IS NULL",
                (now, grant_id, owner_scope.value, owner_scope_id),
            )
            revoked = cursor.rowcount > 0
            outcome = "success" if revoked else "not_found"
            if not revoked:
                exists = self._connection.execute(
                    "SELECT 1 FROM memory_grants WHERE grant_id = ?",
                    (grant_id,),
                ).fetchone()
                if exists is not None:
                    outcome = "denied"
            self._insert_event(
                "revoke_share",
                outcome,
                scope=owner_scope,
                scope_id=owner_scope_id,
                task_id=task_id,
                detail=f"grant_id={grant_id}",
            )
            return revoked

    def get_shared(
        self,
        memory_id: str,
        *,
        grantee_scope: MemoryScope,
        grantee_scope_id: str,
        now: datetime | None = None,
        task_id: str | None = None,
    ) -> MemoryEntry | None:
        if not isinstance(memory_id, str) or not memory_id.strip():
            raise ValueError("memory_id cannot be empty.")
        grantee_scope, grantee_scope_id = self._validate_scope(
            grantee_scope, grantee_scope_id
        )
        reference = _ensure_utc(now) if now is not None else datetime.now(timezone.utc)
        with self._lock, self._connection:
            grant_row = self._connection.execute(
                """
                SELECT * FROM memory_grants
                WHERE memory_id = ? AND grantee_scope = ? AND grantee_scope_id = ?
                  AND revoked_at IS NULL
                  AND (expires_at IS NULL OR expires_at > ?)
                ORDER BY created_at DESC LIMIT 1
                """,
                (
                    memory_id,
                    grantee_scope.value,
                    grantee_scope_id,
                    reference.isoformat(),
                ),
            ).fetchone()
            if grant_row is None:
                exists = self._connection.execute(
                    "SELECT 1 FROM memory_entries WHERE memory_id = ?",
                    (memory_id,),
                ).fetchone()
                self._insert_event(
                    "read",
                    "denied" if exists is not None else "not_found",
                    scope=grantee_scope,
                    scope_id=grantee_scope_id,
                    memory_id=memory_id,
                    task_id=task_id,
                    detail="shared_without_active_grant",
                )
                return None
            grant = MemoryGrant.from_row(grant_row)
            row = self._connection.execute(
                "SELECT payload FROM memory_entries "
                "WHERE memory_id = ? AND scope = ? AND scope_id = ?",
                (
                    memory_id,
                    grant.owner_scope.value,
                    grant.owner_scope_id,
                ),
            ).fetchone()
            if row is None:
                self._insert_event(
                    "read",
                    "not_found",
                    scope=grantee_scope,
                    scope_id=grantee_scope_id,
                    memory_id=memory_id,
                    task_id=task_id,
                    detail=(
                        f"shared_from={grant.owner_scope.value}:{grant.owner_scope_id};"
                        f"grant_id={grant.grant_id}"
                    ),
                )
                return None
            entry = MemoryEntry.from_dict(self._decode_payload(row["payload"]))
            if entry.scope is not grant.owner_scope or entry.scope_id != grant.owner_scope_id:
                self._insert_event(
                    "read",
                    "denied",
                    scope=grantee_scope,
                    scope_id=grantee_scope_id,
                    memory_id=memory_id,
                    task_id=task_id,
                    detail=f"shared_scope_mismatch;grant_id={grant.grant_id}",
                )
                return None
            detail = (
                f"shared_from={grant.owner_scope.value}:{grant.owner_scope_id};"
                f"grant_id={grant.grant_id}"
            )
            if entry.is_expired(reference):
                self._insert_event(
                    "read",
                    "expired",
                    scope=grantee_scope,
                    scope_id=grantee_scope_id,
                    memory_id=memory_id,
                    kind=entry.kind.value,
                    task_id=task_id,
                    detail=detail,
                )
                return None
            self._insert_event(
                "read",
                "success",
                scope=grantee_scope,
                scope_id=grantee_scope_id,
                memory_id=memory_id,
                kind=entry.kind.value,
                task_id=task_id,
                detail=detail,
            )
            return entry

    def rotate_encryption_key(self, new_key: str | bytes) -> int:
        """Atomically re-encrypt every memory payload under a new AES-GCM key.

        The in-memory key changes only after the database transaction commits.
        """
        if not isinstance(new_key, (str, bytes)):
            raise TypeError("new_key must be URL-safe base64 text or bytes.")
        decoded_new_key = self._decode_key(new_key)
        if self._encryption_key is None:
            raise RuntimeError(
                "Cannot rotate memory encryption without the current NEEMAN_MEMORY_KEY."
            )
        from cryptography.hazmat.primitives.ciphers.aead import AESGCM

        old_key = self._encryption_key
        updated = 0
        with self._lock:
            self._connection.execute("BEGIN IMMEDIATE")
            try:
                rows = self._connection.execute(
                    "SELECT memory_id, payload FROM memory_entries"
                ).fetchall()
                replacements: list[tuple[str, str]] = []
                for row in rows:
                    payload = row["payload"]
                    if payload.startswith("enc:v1:"):
                        blob = base64.urlsafe_b64decode(payload[7:].encode("ascii"))
                        try:
                            clear = AESGCM(old_key).decrypt(
                                blob[:12], blob[12:], MEMORY_AAD
                            )
                        except Exception as exc:
                            raise RuntimeError(
                                "Memory storage authentication failed; wrong key "
                                "or corrupted data."
                            ) from exc
                    else:
                        clear = payload.encode("utf-8")
                    nonce = os.urandom(12)
                    encrypted = AESGCM(decoded_new_key).encrypt(
                        nonce, clear, MEMORY_AAD
                    )
                    replacements.append(
                        (
                            "enc:v1:"
                            + base64.urlsafe_b64encode(nonce + encrypted).decode(
                                "ascii"
                            ),
                            row["memory_id"],
                        )
                    )
                self._connection.executemany(
                    "UPDATE memory_entries SET payload = ? WHERE memory_id = ?",
                    replacements,
                )
                self._connection.commit()
                updated = len(replacements)
            except Exception:
                self._connection.rollback()
                raise
            self._encryption_key = decoded_new_key
            self.encryption_enabled = True
        return updated

    def delete(
        self,
        memory_id: str,
        *,
        scope: MemoryScope,
        scope_id: str,
        task_id: str | None = None,
    ) -> bool:
        if not isinstance(memory_id, str) or not memory_id.strip():
            raise ValueError("memory_id cannot be empty.")
        scope, scope_id = self._validate_scope(scope, scope_id)
        with self._lock, self._connection:
            cursor = self._connection.execute(
                "DELETE FROM memory_entries "
                "WHERE memory_id = ? AND scope = ? AND scope_id = ?",
                (memory_id, scope.value, scope_id),
            )
            deleted = cursor.rowcount > 0
            if deleted:
                self._connection.execute(
                    "DELETE FROM memory_grants WHERE memory_id = ? "
                    "AND owner_scope = ? AND owner_scope_id = ?",
                    (memory_id, scope.value, scope_id),
                )
            outcome = "success" if deleted else "not_found"
            if not deleted:
                exists = self._connection.execute(
                    "SELECT 1 FROM memory_entries WHERE memory_id = ?",
                    (memory_id,),
                ).fetchone()
                if exists is not None:
                    outcome = "denied"
            self._insert_event(
                "forget",
                outcome,
                scope=scope,
                scope_id=scope_id,
                memory_id=memory_id,
                task_id=task_id,
            )
            return deleted

    def list_expired_ids(
        self,
        *,
        scope: MemoryScope,
        scope_id: str,
        now: datetime | None = None,
    ) -> list[str]:
        scope, scope_id = self._validate_scope(scope, scope_id)
        reference = _ensure_utc(now) if now is not None else datetime.now(timezone.utc)
        with self._lock:
            rows = self._connection.execute(
                "SELECT memory_id FROM memory_entries "
                "WHERE scope = ? AND scope_id = ? "
                "AND expires_at IS NOT NULL AND expires_at <= ? "
                "ORDER BY memory_id",
                (scope.value, scope_id, reference.isoformat()),
            ).fetchall()
        return [row["memory_id"] for row in rows]

    def purge_expired(
        self,
        *,
        scope: MemoryScope,
        scope_id: str,
        now: datetime | None = None,
        task_id: str | None = None,
    ) -> int:
        scope, scope_id = self._validate_scope(scope, scope_id)
        reference = _ensure_utc(now) if now is not None else datetime.now(timezone.utc)
        with self._lock, self._connection:
            self._connection.execute(
                "DELETE FROM memory_grants "
                "WHERE owner_scope = ? AND owner_scope_id = ? "
                "AND memory_id IN ("
                "SELECT memory_id FROM memory_entries "
                "WHERE scope = ? AND scope_id = ? "
                "AND expires_at IS NOT NULL AND expires_at <= ?"
                ")",
                (
                    scope.value,
                    scope_id,
                    scope.value,
                    scope_id,
                    reference.isoformat(),
                ),
            )
            cursor = self._connection.execute(
                "DELETE FROM memory_entries "
                "WHERE scope = ? AND scope_id = ? "
                "AND expires_at IS NOT NULL AND expires_at <= ?",
                (scope.value, scope_id, reference.isoformat()),
            )
            removed = max(0, cursor.rowcount)
            self._insert_event(
                "expire",
                "success",
                scope=scope,
                scope_id=scope_id,
                task_id=task_id,
                detail=f"removed={removed}",
            )
            return removed

    def list_events(
        self,
        *,
        scope: MemoryScope | None = None,
        scope_id: str | None = None,
        limit: int = 200,
    ) -> list[dict[str, Any]]:
        if isinstance(limit, bool) or not isinstance(limit, int) or limit < 1:
            raise ValueError("limit must be a positive integer.")
        clauses: list[str] = []
        parameters: list[Any] = []
        if scope is not None:
            scope, _ = self._validate_scope(scope, scope_id or "unused")
            clauses.append("scope = ?")
            parameters.append(scope.value)
        if scope_id is not None:
            if not isinstance(scope_id, str) or not scope_id.strip():
                raise ValueError("scope_id cannot be empty.")
            clauses.append("scope_id = ?")
            parameters.append(scope_id)
        query = "SELECT * FROM memory_events"
        if clauses:
            query += " WHERE " + " AND ".join(clauses)
        query += " ORDER BY event_id ASC LIMIT ?"
        parameters.append(limit)
        with self._lock:
            rows = self._connection.execute(query, parameters).fetchall()
        return [dict(row) for row in rows]

    def close(self) -> None:
        with self._lock:
            self._connection.close()
