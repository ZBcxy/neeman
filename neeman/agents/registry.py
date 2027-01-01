"""Agent Registry: identity, capability discovery and enabled/disabled state."""

from __future__ import annotations

import threading
from datetime import datetime, timezone
from typing import Any, Iterable
from uuid import uuid4

from neeman.agents.models import AgentProfile
from neeman.tools.audit import AgentAuditRecord, AuditStorage
from neeman.tools.base import normalize_tool_labels


class AgentRegistryError(RuntimeError):
    """Agent registry operation failed."""


class AgentRegistry:
    """Thread-safe registry of declarative agent profiles with audited changes."""

    def __init__(
        self,
        *,
        audit_storage: AuditStorage | None = None,
        redactor: Any | None = None,
    ) -> None:
        if audit_storage is not None and not isinstance(audit_storage, AuditStorage):
            raise TypeError("audit_storage must be an AuditStorage or None.")
        if redactor is not None and not callable(getattr(redactor, "redact_text", None)):
            raise TypeError("redactor must provide redact_text or be None.")
        self.audit_storage = audit_storage
        self.redactor = redactor
        self._profiles: dict[str, AgentProfile] = {}
        self._disabled: set[str] = set()
        self._lock = threading.RLock()

    def _persist(
        self,
        action: str,
        agent_id: str,
        details: dict[str, Any] | None = None,
        *,
        task_id: str | None = None,
    ) -> None:
        if self.audit_storage is None:
            return
        safe_details = dict(details or {})
        if self.redactor is not None:
            safe_details = self.redactor.redact(safe_details)
        self.audit_storage.save_agent_event(
            AgentAuditRecord(
                event_id=str(uuid4()),
                agent_id=agent_id,
                action=action,
                timestamp=datetime.now(timezone.utc),
                task_id=task_id,
                details=safe_details,
            )
        )

    @staticmethod
    def _validate_agent_id(agent_id: str) -> str:
        if not isinstance(agent_id, str) or not agent_id.strip():
            raise ValueError("agent_id must be a non-empty string.")
        return agent_id.strip()

    @staticmethod
    def _validate_actor(actor: str) -> str:
        if not isinstance(actor, str) or not actor.strip():
            raise ValueError("actor must be a non-empty string.")
        return actor.strip()

    def register(
        self,
        profile: AgentProfile,
        *,
        actor: str = "system",
    ) -> AgentProfile:
        if not isinstance(profile, AgentProfile):
            raise TypeError("profile must be an AgentProfile instance.")
        actor = self._validate_actor(actor)
        with self._lock:
            if profile.agent_id in self._profiles:
                raise AgentRegistryError(
                    f"Agent already registered: {profile.agent_id}"
                )
            self._persist(
                "register",
                profile.agent_id,
                {
                    "actor": actor,
                    "name": profile.name,
                    "version": profile.version,
                    "capabilities": list(profile.capabilities),
                    "tags": list(profile.tags),
                    "allowed_tools": (
                        None
                        if profile.allowed_tools is None
                        else list(profile.allowed_tools)
                    ),
                    "denied_tools": list(profile.denied_tools),
                    "risk_ceiling": profile.risk_ceiling,
                    "allowed_agents": (
                        None
                        if profile.allowed_agents is None
                        else list(profile.allowed_agents)
                    ),
                },
            )
            self._profiles[profile.agent_id] = profile
            self._disabled.discard(profile.agent_id)
            return profile

    def unregister(
        self,
        agent_id: str,
        *,
        actor: str = "system",
        reason: str | None = None,
    ) -> AgentProfile:
        agent_id = self._validate_agent_id(agent_id)
        actor = self._validate_actor(actor)
        with self._lock:
            profile = self._profiles.get(agent_id)
            if profile is None:
                raise KeyError(f"Agent not found: {agent_id}")
            self._persist(
                "unregister",
                agent_id,
                {"actor": actor, "reason": reason},
            )
            self._profiles.pop(agent_id)
            self._disabled.discard(agent_id)
            return profile

    def disable(
        self,
        agent_id: str,
        *,
        actor: str = "system",
        reason: str | None = None,
    ) -> AgentProfile:
        agent_id = self._validate_agent_id(agent_id)
        actor = self._validate_actor(actor)
        with self._lock:
            profile = self._profiles.get(agent_id)
            if profile is None:
                raise KeyError(f"Agent not found: {agent_id}")
            if agent_id in self._disabled:
                raise AgentRegistryError(f"Agent already disabled: {agent_id}")
            self._persist(
                "disable",
                agent_id,
                {"actor": actor, "reason": reason},
            )
            self._disabled.add(agent_id)
            return profile

    def enable(
        self,
        agent_id: str,
        *,
        actor: str = "system",
    ) -> AgentProfile:
        agent_id = self._validate_agent_id(agent_id)
        actor = self._validate_actor(actor)
        with self._lock:
            profile = self._profiles.get(agent_id)
            if profile is None:
                raise KeyError(f"Agent not found: {agent_id}")
            if agent_id not in self._disabled:
                raise AgentRegistryError(f"Agent already enabled: {agent_id}")
            self._persist(
                "enable",
                agent_id,
                {"actor": actor},
            )
            self._disabled.discard(agent_id)
            return profile

    def get(self, agent_id: str) -> AgentProfile | None:
        if not isinstance(agent_id, str) or not agent_id.strip():
            return None
        with self._lock:
            return self._profiles.get(agent_id.strip())

    def require(self, agent_id: str, *, active: bool = True) -> AgentProfile:
        agent_id = self._validate_agent_id(agent_id)
        with self._lock:
            profile = self._profiles.get(agent_id)
            if profile is None:
                raise KeyError(f"Agent not found: {agent_id}")
            if active and agent_id in self._disabled:
                raise PermissionError(f"Agent is disabled: {agent_id}")
            return profile

    def is_enabled(self, agent_id: str) -> bool:
        with self._lock:
            return agent_id in self._profiles and agent_id not in self._disabled

    def exists(self, agent_id: str) -> bool:
        with self._lock:
            return agent_id in self._profiles

    def count(self) -> int:
        with self._lock:
            return len(self._profiles)

    def list_profiles(self, *, include_disabled: bool = False) -> list[AgentProfile]:
        if not isinstance(include_disabled, bool):
            raise TypeError("include_disabled must be a boolean.")
        with self._lock:
            profiles = [
                profile
                for agent_id, profile in self._profiles.items()
                if include_disabled or agent_id not in self._disabled
            ]
        return sorted(profiles, key=lambda item: item.agent_id)

    def find(
        self,
        *,
        capabilities: Iterable[str] | str | None = None,
        tags: Iterable[str] | str | None = None,
        include_disabled: bool = False,
    ) -> list[AgentProfile]:
        required_caps = set(normalize_tool_labels(capabilities, "capabilities"))
        required_tags = set(normalize_tool_labels(tags, "tags"))
        return [
            profile
            for profile in self.list_profiles(include_disabled=include_disabled)
            if required_caps.issubset(set(profile.capabilities))
            and required_tags.issubset(set(profile.tags))
        ]

    def catalog(self, *, include_disabled: bool = False) -> list[dict[str, Any]]:
        if not isinstance(include_disabled, bool):
            raise TypeError("include_disabled must be a boolean.")
        with self._lock:
            entries = []
            for agent_id, profile in self._profiles.items():
                if not include_disabled and agent_id in self._disabled:
                    continue
                payload = profile.to_dict()
                payload["enabled"] = agent_id not in self._disabled
                entries.append(payload)
        return sorted(entries, key=lambda item: item["agent_id"])
