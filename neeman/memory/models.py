from __future__ import annotations

import math
from dataclasses import dataclass, field
from datetime import datetime, timezone
from enum import Enum
from typing import Any
from uuid import uuid4


class MemoryKind(str, Enum):
    SHORT_TERM = "short_term"
    LONG_TERM = "long_term"
    PREFERENCE = "preference"
    WORKSPACE = "workspace"
    TASK_HISTORY = "task_history"
    KNOWLEDGE = "knowledge"


class MemoryScope(str, Enum):
    USER = "user"
    SESSION = "session"
    WORKSPACE = "workspace"
    AGENT = "agent"


def _parse_datetime(value: Any, field_name: str) -> datetime:
    if isinstance(value, datetime):
        parsed = value
    elif isinstance(value, str) and value.strip():
        try:
            parsed = datetime.fromisoformat(value)
        except ValueError as exc:
            raise ValueError(f"{field_name} must be an ISO-8601 timestamp.") from exc
    else:
        raise TypeError(f"{field_name} must be a datetime or ISO-8601 timestamp.")
    if parsed.tzinfo is None:
        parsed = parsed.replace(tzinfo=timezone.utc)
    return parsed.astimezone(timezone.utc)


@dataclass
class MemoryEntry:
    """A single scoped memory record.

    Scope and scope_id define the isolation boundary. Storage operations must
    always supply both and must never return an entry that belongs to another
    scope, even if the memory_id is known.
    """

    content: str
    kind: MemoryKind = MemoryKind.SHORT_TERM
    scope: MemoryScope = MemoryScope.SESSION
    scope_id: str = "default"
    memory_id: str = field(default_factory=lambda: str(uuid4()))
    tags: list[str] = field(default_factory=list)
    metadata: dict[str, Any] = field(default_factory=dict)
    importance: float = 0.5
    source_task_id: str | None = None
    created_at: datetime = field(
        default_factory=lambda: datetime.now(timezone.utc)
    )
    updated_at: datetime = field(
        default_factory=lambda: datetime.now(timezone.utc)
    )
    expires_at: datetime | None = None

    def __post_init__(self) -> None:
        if not isinstance(self.content, str) or not self.content.strip():
            raise ValueError("Memory content cannot be empty.")
        if not isinstance(self.memory_id, str) or not self.memory_id.strip():
            raise ValueError("Memory ID cannot be empty.")
        if not isinstance(self.scope_id, str) or not self.scope_id.strip():
            raise ValueError("Memory scope_id cannot be empty.")
        if not isinstance(self.kind, MemoryKind):
            try:
                self.kind = MemoryKind(self.kind)
            except (ValueError, TypeError) as exc:
                raise ValueError(f"Invalid memory kind: {self.kind}") from exc
        if not isinstance(self.scope, MemoryScope):
            try:
                self.scope = MemoryScope(self.scope)
            except (ValueError, TypeError) as exc:
                raise ValueError(f"Invalid memory scope: {self.scope}") from exc
        if not isinstance(self.tags, list) or any(
            not isinstance(tag, str) or not tag.strip() for tag in self.tags
        ):
            raise ValueError("tags must be a list of non-empty strings.")
        if not isinstance(self.metadata, dict):
            raise TypeError("metadata must be a dictionary.")
        if (
            isinstance(self.importance, bool)
            or not isinstance(self.importance, (int, float))
            or not math.isfinite(self.importance)
            or not 0.0 <= float(self.importance) <= 1.0
        ):
            raise ValueError("importance must be a finite number between 0 and 1.")
        self.importance = float(self.importance)
        if self.source_task_id is not None and (
            not isinstance(self.source_task_id, str) or not self.source_task_id.strip()
        ):
            raise ValueError("source_task_id must be a non-empty string or None.")
        self.created_at = _parse_datetime(self.created_at, "created_at")
        self.updated_at = _parse_datetime(self.updated_at, "updated_at")
        if self.expires_at is not None:
            self.expires_at = _parse_datetime(self.expires_at, "expires_at")

    def is_expired(self, now: datetime | None = None) -> bool:
        if self.expires_at is None:
            return False
        reference = now if now is not None else datetime.now(timezone.utc)
        if reference.tzinfo is None:
            reference = reference.replace(tzinfo=timezone.utc)
        return self.expires_at <= reference

    def to_dict(self) -> dict[str, Any]:
        return {
            "memory_id": self.memory_id,
            "kind": self.kind.value,
            "scope": self.scope.value,
            "scope_id": self.scope_id,
            "content": self.content,
            "tags": list(self.tags),
            "metadata": dict(self.metadata),
            "importance": self.importance,
            "source_task_id": self.source_task_id,
            "created_at": self.created_at.isoformat(),
            "updated_at": self.updated_at.isoformat(),
            "expires_at": self.expires_at.isoformat() if self.expires_at else None,
        }

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> "MemoryEntry":
        if not isinstance(data, dict):
            raise TypeError("Memory data must be a dictionary.")
        return cls(
            content=data["content"],
            kind=MemoryKind(data.get("kind", MemoryKind.SHORT_TERM.value)),
            scope=MemoryScope(data.get("scope", MemoryScope.SESSION.value)),
            scope_id=data["scope_id"],
            memory_id=data["memory_id"],
            tags=list(data.get("tags", [])),
            metadata=dict(data.get("metadata", {})),
            importance=data.get("importance", 0.5),
            source_task_id=data.get("source_task_id"),
            created_at=_parse_datetime(data.get("created_at"), "created_at")
            if data.get("created_at") is not None
            else datetime.now(timezone.utc),
            updated_at=_parse_datetime(data.get("updated_at"), "updated_at")
            if data.get("updated_at") is not None
            else datetime.now(timezone.utc),
            expires_at=_parse_datetime(data["expires_at"], "expires_at")
            if data.get("expires_at") is not None
            else None,
        )


@dataclass
class MemoryGrant:
    """An explicit owner-authorized read grant to another memory scope."""

    memory_id: str
    owner_scope: MemoryScope
    owner_scope_id: str
    grantee_scope: MemoryScope
    grantee_scope_id: str
    granted_by: str
    permission: str = "read"
    grant_id: str = field(default_factory=lambda: str(uuid4()))
    created_at: datetime = field(
        default_factory=lambda: datetime.now(timezone.utc)
    )
    expires_at: datetime | None = None
    revoked_at: datetime | None = None

    def __post_init__(self) -> None:
        for name in (
            "memory_id",
            "owner_scope_id",
            "grantee_scope_id",
            "granted_by",
            "grant_id",
        ):
            value = getattr(self, name)
            if not isinstance(value, str) or not value.strip():
                raise ValueError(f"{name} cannot be empty.")
        if not isinstance(self.owner_scope, MemoryScope):
            try:
                self.owner_scope = MemoryScope(self.owner_scope)
            except (ValueError, TypeError) as exc:
                raise ValueError(f"Invalid owner scope: {self.owner_scope}") from exc
        if not isinstance(self.grantee_scope, MemoryScope):
            try:
                self.grantee_scope = MemoryScope(self.grantee_scope)
            except (ValueError, TypeError) as exc:
                raise ValueError(f"Invalid grantee scope: {self.grantee_scope}") from exc
        if self.permission != "read":
            raise ValueError("Only read grants are supported.")
        self.created_at = _parse_datetime(self.created_at, "created_at")
        if self.expires_at is not None:
            self.expires_at = _parse_datetime(self.expires_at, "expires_at")
        if self.revoked_at is not None:
            self.revoked_at = _parse_datetime(self.revoked_at, "revoked_at")

    def is_active(self, now: datetime | None = None) -> bool:
        if self.revoked_at is not None:
            return False
        if self.expires_at is None:
            return True
        reference = now if now is not None else datetime.now(timezone.utc)
        if reference.tzinfo is None:
            reference = reference.replace(tzinfo=timezone.utc)
        return self.expires_at > reference

    @classmethod
    def from_row(cls, row: Any) -> "MemoryGrant":
        return cls(
            grant_id=row["grant_id"],
            memory_id=row["memory_id"],
            owner_scope=MemoryScope(row["owner_scope"]),
            owner_scope_id=row["owner_scope_id"],
            grantee_scope=MemoryScope(row["grantee_scope"]),
            grantee_scope_id=row["grantee_scope_id"],
            permission=row["permission"],
            granted_by=row["granted_by"],
            created_at=row["created_at"],
            expires_at=row["expires_at"],
            revoked_at=row["revoked_at"],
        )

    def to_dict(self) -> dict[str, Any]:
        return {
            "grant_id": self.grant_id,
            "memory_id": self.memory_id,
            "owner_scope": self.owner_scope.value,
            "owner_scope_id": self.owner_scope_id,
            "grantee_scope": self.grantee_scope.value,
            "grantee_scope_id": self.grantee_scope_id,
            "permission": self.permission,
            "granted_by": self.granted_by,
            "created_at": self.created_at.isoformat(),
            "expires_at": self.expires_at.isoformat() if self.expires_at else None,
            "revoked_at": self.revoked_at.isoformat() if self.revoked_at else None,
        }
