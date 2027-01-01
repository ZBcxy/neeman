"""Tool lifecycle management with audited state transitions."""

from __future__ import annotations

from dataclasses import dataclass, field, replace
from datetime import datetime, timezone
from enum import Enum
from threading import RLock
from typing import Any
from uuid import uuid4

from neeman.tools.audit import AuditStorage, LifecycleAuditRecord
from neeman.tools.base import ToolDefinition
from neeman.tools.registry import ToolRegistry


class ToolLifecycleState(str, Enum):
    """Lifecycle states for a managed tool."""

    ACTIVE = "active"
    DISABLED = "disabled"
    DEPRECATED = "deprecated"
    RETIRED = "retired"


@dataclass
class ToolLifecycleEvent:
    """One auditable lifecycle transition."""

    event_id: str
    tool_name: str
    action: str
    from_state: str | None
    to_state: str | None
    version: str | None
    timestamp: datetime
    actor: str = "system"
    reason: str | None = None
    details: dict[str, Any] = field(default_factory=dict)

    def to_dict(self) -> dict[str, Any]:
        return {
            "event_id": self.event_id,
            "tool_name": self.tool_name,
            "action": self.action,
            "from_state": self.from_state,
            "to_state": self.to_state,
            "version": self.version,
            "timestamp": self.timestamp.isoformat(),
            "actor": self.actor,
            "reason": self.reason,
            "details": dict(self.details),
        }


@dataclass
class ToolLifecycleRecord:
    """Current lifecycle record for a tool name."""

    name: str
    version: str
    state: ToolLifecycleState
    source: str
    registered_at: datetime
    updated_at: datetime
    reason: str | None = None
    replacement: str | None = None
    permission: str | None = None
    risk_level: str = "unclassified"
    side_effects: tuple[str, ...] = ()
    timeout_seconds: float | None = None
    idempotent: bool = False
    capabilities: tuple[str, ...] = ()
    tags: tuple[str, ...] = ()
    requires_workspace: bool = False
    tool: ToolDefinition | None = field(
        default=None,
        repr=False,
        compare=False,
    )

    def to_dict(self) -> dict[str, Any]:
        return {
            "name": self.name,
            "version": self.version,
            "state": self.state.value,
            "source": self.source,
            "registered_at": self.registered_at.isoformat(),
            "updated_at": self.updated_at.isoformat(),
            "reason": self.reason,
            "replacement": self.replacement,
            "permission": self.permission,
            "risk_level": self.risk_level,
            "side_effects": list(self.side_effects),
            "timeout_seconds": self.timeout_seconds,
            "idempotent": self.idempotent,
            "capabilities": list(self.capabilities),
            "tags": list(self.tags),
            "requires_workspace": self.requires_workspace,
        }


class ToolLifecycleManager:
    """Manage registration, enabling, deprecation, upgrades and uninstall.

    Mutations are synchronized and persisted to ``AuditStorage`` when provided.
    If audit persistence fails, the registry and in-memory state are rolled back
    and a ``RuntimeError`` is raised (fail-closed).
    """

    def __init__(
        self,
        registry: ToolRegistry,
        *,
        audit_storage: AuditStorage | None = None,
        redactor: Any | None = None,
    ) -> None:
        if not isinstance(registry, ToolRegistry):
            raise TypeError("registry must be a ToolRegistry.")
        if audit_storage is not None and not isinstance(
            audit_storage, AuditStorage
        ):
            raise TypeError("audit_storage must be an AuditStorage or None.")
        if redactor is not None and not callable(
            getattr(redactor, "redact_text", None)
        ):
            raise TypeError("redactor must provide redact_text or be None.")

        self.registry = registry
        self.audit_storage = audit_storage
        self.redactor = redactor
        self._lock = RLock()
        self._records: dict[str, ToolLifecycleRecord] = {}
        self._history: list[ToolLifecycleEvent] = []

        now = self._now()
        for tool in registry.list_tools():
            self._records[tool.name] = self._record_for(
                tool,
                state=ToolLifecycleState.ACTIVE,
                source="existing",
                now=now,
            )

    @staticmethod
    def _now() -> datetime:
        return datetime.now(timezone.utc)

    @staticmethod
    def _validate_name(name: str) -> str:
        if not isinstance(name, str) or not name.strip():
            raise ValueError("Tool name cannot be empty.")
        return name.strip()

    @staticmethod
    def _validate_optional_text(value: str | None, field_name: str) -> str | None:
        if value is None:
            return None
        if not isinstance(value, str) or not value.strip():
            raise ValueError(f"{field_name} must be a non-empty string or None.")
        return value.strip()

    def _safe_reason(self, reason: str | None, field_name: str = "reason") -> str | None:
        reason = self._validate_optional_text(reason, field_name)
        if reason is not None and self.redactor is not None:
            reason = self.redactor.redact_text(reason)
        return reason

    @staticmethod
    def _record_for(
        tool: ToolDefinition,
        *,
        state: ToolLifecycleState,
        source: str,
        now: datetime,
        registered_at: datetime | None = None,
        reason: str | None = None,
        replacement: str | None = None,
    ) -> ToolLifecycleRecord:
        return ToolLifecycleRecord(
            name=tool.name,
            version=tool.version,
            state=state,
            source=source,
            registered_at=registered_at or now,
            updated_at=now,
            reason=reason,
            replacement=replacement,
            permission=tool.declared_permission,
            risk_level=tool.risk_level,
            side_effects=tuple(tool.side_effects),
            timeout_seconds=tool.timeout_seconds,
            idempotent=tool.idempotent,
            capabilities=tuple(tool.capabilities),
            tags=tuple(tool.tags),
            requires_workspace=tool.requires_workspace,
            tool=tool,
        )

    def _event(
        self,
        tool: ToolDefinition,
        action: str,
        *,
        from_state: ToolLifecycleState | None,
        to_state: ToolLifecycleState | None,
        now: datetime,
        actor: str = "system",
        reason: str | None = None,
        details: dict[str, Any] | None = None,
    ) -> ToolLifecycleEvent:
        return ToolLifecycleEvent(
            event_id=str(uuid4()),
            tool_name=tool.name,
            action=action,
            from_state=from_state.value if from_state is not None else None,
            to_state=to_state.value if to_state is not None else None,
            version=tool.version,
            timestamp=now,
            actor=actor,
            reason=reason,
            details={
                "risk_level": tool.risk_level,
                "side_effects": list(tool.side_effects),
                "timeout_seconds": tool.timeout_seconds,
                "idempotent": tool.idempotent,
                "declared_permission": tool.declared_permission,
                "capabilities": list(tool.capabilities),
                "tags": list(tool.tags),
                "requires_workspace": tool.requires_workspace,
                **(details or {}),
            },
        )

    def _persist_event(self, event: ToolLifecycleEvent) -> None:
        if self.audit_storage is None:
            return
        self.audit_storage.save_lifecycle_event(
            LifecycleAuditRecord(
                event_id=event.event_id,
                tool_name=event.tool_name,
                action=event.action,
                from_state=event.from_state,
                to_state=event.to_state,
                version=event.version,
                timestamp=event.timestamp,
                reason=event.reason,
                details=dict(event.details),
            )
        )

    def _commit(
        self,
        *,
        name: str,
        new_record: ToolLifecycleRecord,
        event: ToolLifecycleEvent,
        previous_record: ToolLifecycleRecord | None,
        previous_tool: ToolDefinition | None,
        register_tool: ToolDefinition | None = None,
        unregister: bool = False,
    ) -> ToolLifecycleRecord:
        try:
            if unregister:
                self.registry.unregister(name)
            if register_tool is not None:
                if self.registry.exists(name):
                    self.registry.unregister(name)
                self.registry.register(register_tool)
            self._records[name] = new_record
            self._history.append(event)
            self._persist_event(event)
        except Exception as exc:
            self._history = [
                item for item in self._history if item.event_id != event.event_id
            ]
            self.registry.unregister(name)
            if previous_tool is not None:
                self.registry.register(previous_tool)
            if previous_record is None:
                self._records.pop(name, None)
            else:
                self._records[name] = previous_record
            raise RuntimeError(
                f"Tool lifecycle {event.action} failed for '{name}': {exc}"
            ) from exc
        return new_record

    def register(
        self,
        tool: ToolDefinition,
        *,
        source: str = "custom",
        replace_existing: bool = False,
        actor: str = "system",
    ) -> ToolLifecycleRecord:
        """Register a tool; use ``upgrade`` or ``replace_existing`` for a new version."""
        if not isinstance(tool, ToolDefinition):
            raise TypeError("tool must be a ToolDefinition instance.")
        if not isinstance(source, str) or not source.strip():
            raise ValueError("source must be a non-empty string.")
        source = source.strip()
        if not isinstance(actor, str) or not actor.strip():
            raise ValueError("actor must be a non-empty string.")

        with self._lock:
            existing = self._records.get(tool.name)
            if existing is not None and existing.state != ToolLifecycleState.RETIRED:
                if not replace_existing:
                    raise ValueError(
                        f"Tool already registered: {tool.name} "
                        f"(state={existing.state.value}); use upgrade()."
                    )
                return self._upgrade_locked(
                    tool,
                    existing=existing,
                    source=source,
                    actor=actor,
                )

            if self.registry.exists(tool.name):
                raise ValueError(
                    f"Tool already exists in registry outside lifecycle management: {tool.name}"
                )

            now = self._now()
            new_record = self._record_for(
                tool,
                state=ToolLifecycleState.ACTIVE,
                source=source,
                now=now,
            )
            event = self._event(
                tool,
                "register",
                from_state=existing.state if existing is not None else None,
                to_state=ToolLifecycleState.ACTIVE,
                now=now,
                actor=actor,
                details={"source": source},
            )
            return self._commit(
                name=tool.name,
                new_record=new_record,
                event=event,
                previous_record=existing,
                previous_tool=self.registry.get(tool.name),
                register_tool=tool,
            )

    def upgrade(
        self,
        tool: ToolDefinition,
        *,
        source: str | None = None,
        actor: str = "system",
    ) -> ToolLifecycleRecord:
        """Replace an existing managed tool with a new definition/version."""
        if not isinstance(tool, ToolDefinition):
            raise TypeError("tool must be a ToolDefinition instance.")
        if not isinstance(actor, str) or not actor.strip():
            raise ValueError("actor must be a non-empty string.")
        with self._lock:
            existing = self._records.get(tool.name)
            if existing is None:
                raise ValueError(f"Tool not found for upgrade: {tool.name}")
            if existing.state == ToolLifecycleState.RETIRED:
                raise ValueError(
                    f"Cannot upgrade retired tool: {tool.name}; register it again."
                )
            effective_source = source if source is not None else existing.source
            if not isinstance(effective_source, str) or not effective_source.strip():
                raise ValueError("source must be a non-empty string.")
            return self._upgrade_locked(
                tool,
                existing=existing,
                source=effective_source.strip(),
                actor=actor,
            )

    def _upgrade_locked(
        self,
        tool: ToolDefinition,
        *,
        existing: ToolLifecycleRecord,
        source: str,
        actor: str,
    ) -> ToolLifecycleRecord:
        now = self._now()
        new_record = self._record_for(
            tool,
            state=ToolLifecycleState.ACTIVE,
            source=source,
            now=now,
            registered_at=existing.registered_at,
        )
        event = self._event(
            tool,
            "upgrade",
            from_state=existing.state,
            to_state=ToolLifecycleState.ACTIVE,
            now=now,
            actor=actor,
            details={
                "source": source,
                "previous_version": existing.version,
                "new_version": tool.version,
            },
        )
        return self._commit(
            name=tool.name,
            new_record=new_record,
            event=event,
            previous_record=existing,
            previous_tool=self.registry.get(tool.name),
            register_tool=tool,
            unregister=True,
        )

    def enable(self, name: str, *, actor: str = "system") -> ToolLifecycleRecord:
        """Re-enable a disabled tool."""
        name = self._validate_name(name)
        if not isinstance(actor, str) or not actor.strip():
            raise ValueError("actor must be a non-empty string.")
        with self._lock:
            record = self._records.get(name)
            if record is None:
                raise ValueError(f"Tool not found: {name}")
            if record.state != ToolLifecycleState.DISABLED:
                raise ValueError(
                    f"Tool '{name}' is {record.state.value}; only disabled tools can be enabled."
                )
            if record.tool is None:
                raise ValueError(f"Tool '{name}' has no stored definition to enable.")
            if self.registry.exists(name):
                raise ValueError(
                    f"Tool already exists in registry outside lifecycle management: {name}"
                )
            now = self._now()
            new_record = replace(
                record,
                state=ToolLifecycleState.ACTIVE,
                updated_at=now,
                reason=None,
            )
            event = self._event(
                record.tool,
                "enable",
                from_state=record.state,
                to_state=ToolLifecycleState.ACTIVE,
                now=now,
                actor=actor,
                details={"source": record.source},
            )
            return self._commit(
                name=name,
                new_record=new_record,
                event=event,
                previous_record=record,
                previous_tool=self.registry.get(name),
                register_tool=record.tool,
            )

    def disable(
        self,
        name: str,
        *,
        reason: str | None = None,
        actor: str = "system",
    ) -> ToolLifecycleRecord:
        """Disable a tool and remove it from the active registry."""
        name = self._validate_name(name)
        if not isinstance(actor, str) or not actor.strip():
            raise ValueError("actor must be a non-empty string.")
        reason = self._safe_reason(reason)
        with self._lock:
            record = self._records.get(name)
            if record is None:
                raise ValueError(f"Tool not found: {name}")
            if record.state not in {
                ToolLifecycleState.ACTIVE,
                ToolLifecycleState.DEPRECATED,
            }:
                raise ValueError(
                    f"Tool '{name}' is {record.state.value}; cannot disable."
                )
            if record.tool is None:
                raise ValueError(f"Tool '{name}' has no stored definition.")
            now = self._now()
            new_record = replace(
                record,
                state=ToolLifecycleState.DISABLED,
                updated_at=now,
                reason=reason,
            )
            event = self._event(
                record.tool,
                "disable",
                from_state=record.state,
                to_state=ToolLifecycleState.DISABLED,
                now=now,
                actor=actor,
                reason=reason,
            )
            return self._commit(
                name=name,
                new_record=new_record,
                event=event,
                previous_record=record,
                previous_tool=self.registry.get(name),
                unregister=True,
            )

    def deprecate(
        self,
        name: str,
        *,
        reason: str | None = None,
        replacement: str | None = None,
        actor: str = "system",
    ) -> ToolLifecycleRecord:
        """Mark an active tool deprecated while keeping it callable."""
        name = self._validate_name(name)
        if not isinstance(actor, str) or not actor.strip():
            raise ValueError("actor must be a non-empty string.")
        reason = self._safe_reason(reason)
        replacement = self._safe_reason(replacement, "replacement")
        if replacement is not None and replacement == name:
            raise ValueError("replacement cannot point to the deprecated tool itself.")
        with self._lock:
            record = self._records.get(name)
            if record is None:
                raise ValueError(f"Tool not found: {name}")
            if record.state != ToolLifecycleState.ACTIVE:
                raise ValueError(
                    f"Tool '{name}' is {record.state.value}; only active tools can be deprecated."
                )
            if record.tool is None:
                raise ValueError(f"Tool '{name}' has no stored definition.")
            now = self._now()
            new_record = replace(
                record,
                state=ToolLifecycleState.DEPRECATED,
                updated_at=now,
                reason=reason,
                replacement=replacement,
            )
            event = self._event(
                record.tool,
                "deprecate",
                from_state=record.state,
                to_state=ToolLifecycleState.DEPRECATED,
                now=now,
                actor=actor,
                reason=reason,
                details={"replacement": replacement},
            )
            return self._commit(
                name=name,
                new_record=new_record,
                event=event,
                previous_record=record,
                previous_tool=self.registry.get(name),
            )

    def unregister(
        self,
        name: str,
        *,
        reason: str | None = None,
        actor: str = "system",
    ) -> ToolLifecycleRecord:
        """Retire a tool and remove it from the active registry."""
        name = self._validate_name(name)
        if not isinstance(actor, str) or not actor.strip():
            raise ValueError("actor must be a non-empty string.")
        reason = self._safe_reason(reason)
        with self._lock:
            record = self._records.get(name)
            if record is None:
                raise ValueError(f"Tool not found: {name}")
            if record.state == ToolLifecycleState.RETIRED:
                raise ValueError(f"Tool already retired: {name}")
            if record.tool is None:
                raise ValueError(f"Tool '{name}' has no stored definition.")
            now = self._now()
            new_record = replace(
                record,
                state=ToolLifecycleState.RETIRED,
                updated_at=now,
                reason=reason,
                replacement=None,
            )
            event = self._event(
                record.tool,
                "unregister",
                from_state=record.state,
                to_state=ToolLifecycleState.RETIRED,
                now=now,
                actor=actor,
                reason=reason,
            )
            return self._commit(
                name=name,
                new_record=new_record,
                event=event,
                previous_record=record,
                previous_tool=self.registry.get(name),
                unregister=True,
            )

    def get_record(self, name: str) -> ToolLifecycleRecord | None:
        name = self._validate_name(name)
        with self._lock:
            return self._records.get(name)

    def list_records(
        self,
        state: ToolLifecycleState | str | None = None,
    ) -> list[ToolLifecycleRecord]:
        target = None
        if state is not None:
            try:
                target = ToolLifecycleState(state)
            except ValueError as exc:
                raise ValueError(f"Invalid lifecycle state: {state}") from exc
        with self._lock:
            records = list(self._records.values())
        records.sort(key=lambda item: item.name)
        if target is not None:
            records = [item for item in records if item.state == target]
        return records

    def list_active_tools(self) -> list[ToolDefinition]:
        return list(self.registry.list_tools())

    def history(self, name: str | None = None) -> list[ToolLifecycleEvent]:
        if name is not None:
            name = self._validate_name(name)
        with self._lock:
            events = list(self._history)
        if name is not None:
            events = [item for item in events if item.tool_name == name]
        return events
