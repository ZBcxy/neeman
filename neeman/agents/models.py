"""Core data models for multi-agent registration, communication and delegation."""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from datetime import datetime, timezone
from typing import Any
from uuid import uuid4

from neeman.config.settings import ModelSettings
from neeman.tools.base import normalize_tool_labels


_AGENT_ID_PATTERN = re.compile(r"^[A-Za-z][A-Za-z0-9_.-]{0,47}$")
_VERSION_PATTERN = re.compile(r"^\d+\.\d+\.\d+(?:[-+][0-9A-Za-z.-]+)?$")
_PERMISSIONS = {"allow", "require_approval", "deny"}
_RISK_LEVELS = {"low", "medium", "high", "critical"}
_MEMORY_SCOPES = {"user", "session", "workspace", "agent"}
_MESSAGE_KINDS = {"message", "request", "response", "handoff", "info", "error"}
_EXECUTION_POLICY_KEYS = {
    "max_tool_rounds",
    "planning_enabled",
    "max_model_tools",
    "stream",
    "capability_discovery_enabled",
    "max_plan_steps",
}
_MAX_MESSAGE_CHARS = 65_536


def _normalize_labels(value: Any, field_name: str) -> tuple[str, ...]:
    if isinstance(value, str):
        raise TypeError(f"{field_name} must be a list or tuple of strings.")
    return tuple(normalize_tool_labels(value, field_name))


def _normalize_strings(value: Any, field_name: str) -> tuple[str, ...]:
    if not isinstance(value, (list, tuple)):
        raise TypeError(f"{field_name} must be a list or tuple of strings.")
    result: list[str] = []
    for item in value:
        if not isinstance(item, str) or not item.strip():
            raise ValueError(f"{field_name} must contain only non-empty strings.")
        normalized = item.strip()
        if normalized not in result:
            result.append(normalized)
    return tuple(result)


@dataclass(frozen=True, kw_only=True)
class AgentProfile:
    """Declarative identity, capability and isolation profile for one agent."""

    agent_id: str
    name: str
    description: str
    version: str = "1.0.0"
    system_prompt: str | None = None
    capabilities: tuple[str, ...] = ()
    tags: tuple[str, ...] = ()
    allowed_tools: tuple[str, ...] | None = None
    denied_tools: tuple[str, ...] = ()
    risk_ceiling: str | None = None
    tool_permissions: dict[str, str] = field(default_factory=dict)
    default_tool_permission: str | None = None
    allowed_agents: tuple[str, ...] | None = None
    memory_scope: str | None = None
    memory_scope_id: str | None = None
    model_settings: ModelSettings | None = None
    execution_policy: dict[str, Any] = field(default_factory=dict)
    metadata: dict[str, Any] = field(default_factory=dict)

    def __post_init__(self) -> None:
        if not isinstance(self.agent_id, str) or not _AGENT_ID_PATTERN.match(
            self.agent_id.strip()
        ):
            raise ValueError(
                "agent_id must start with a letter and contain only letters, "
                "digits, '_', '.', or '-' (max 48 chars)."
            )
        object.__setattr__(self, "agent_id", self.agent_id.strip())

        if not isinstance(self.name, str) or not self.name.strip():
            raise ValueError("Agent name cannot be empty.")
        if not isinstance(self.description, str) or not self.description.strip():
            raise ValueError("Agent description cannot be empty.")

        if not isinstance(self.version, str) or not _VERSION_PATTERN.match(
            self.version.strip()
        ):
            raise ValueError("Agent version must be a semantic version like 1.0.0.")
        object.__setattr__(self, "version", self.version.strip())

        if self.system_prompt is not None:
            if not isinstance(self.system_prompt, str) or not self.system_prompt.strip():
                raise ValueError("system_prompt must be a non-empty string or None.")
            object.__setattr__(self, "system_prompt", self.system_prompt.strip())

        object.__setattr__(
            self, "capabilities", _normalize_labels(self.capabilities, "capabilities")
        )
        object.__setattr__(self, "tags", _normalize_labels(self.tags, "tags"))

        if self.allowed_tools is not None:
            object.__setattr__(
                self,
                "allowed_tools",
                _normalize_strings(self.allowed_tools, "allowed_tools"),
            )
        object.__setattr__(
            self, "denied_tools", _normalize_strings(self.denied_tools, "denied_tools")
        )
        if self.allowed_tools is not None:
            overlap = set(self.allowed_tools) & set(self.denied_tools)
            if overlap:
                raise ValueError(
                    f"allowed_tools and denied_tools overlap: {sorted(overlap)}"
                )

        if self.risk_ceiling is not None and (
            not isinstance(self.risk_ceiling, str)
            or self.risk_ceiling not in _RISK_LEVELS
        ):
            raise ValueError(
                "risk_ceiling must be one of low, medium, high, critical, or None."
            )

        if not isinstance(self.tool_permissions, dict):
            raise TypeError("tool_permissions must be a dictionary.")
        normalized_permissions: dict[str, str] = {}
        for tool_name, permission in self.tool_permissions.items():
            if not isinstance(tool_name, str) or not tool_name.strip():
                raise ValueError("tool_permissions keys must be non-empty strings.")
            if not isinstance(permission, str) or permission not in _PERMISSIONS:
                raise ValueError(
                    "tool_permissions values must be allow, require_approval, or deny."
                )
            normalized_permissions[tool_name.strip()] = permission
        object.__setattr__(self, "tool_permissions", normalized_permissions)

        if self.default_tool_permission is not None and (
            not isinstance(self.default_tool_permission, str)
            or self.default_tool_permission not in _PERMISSIONS
        ):
            raise ValueError(
                "default_tool_permission must be allow, require_approval, deny, or None."
            )

        if self.allowed_agents is not None:
            object.__setattr__(
                self,
                "allowed_agents",
                _normalize_strings(self.allowed_agents, "allowed_agents"),
            )

        if (self.memory_scope is None) != (self.memory_scope_id is None):
            raise ValueError(
                "memory_scope and memory_scope_id must be provided together."
            )
        if self.memory_scope is not None:
            if (
                not isinstance(self.memory_scope, str)
                or self.memory_scope not in _MEMORY_SCOPES
            ):
                raise ValueError(
                    "memory_scope must be one of user, session, workspace, agent."
                )
            if (
                not isinstance(self.memory_scope_id, str)
                or not self.memory_scope_id.strip()
            ):
                raise ValueError("memory_scope_id must be a non-empty string.")

        if self.model_settings is not None and not isinstance(
            self.model_settings, ModelSettings
        ):
            raise TypeError("model_settings must be a ModelSettings instance or None.")

        if not isinstance(self.execution_policy, dict):
            raise TypeError("execution_policy must be a dictionary.")
        unknown_policy = set(self.execution_policy) - _EXECUTION_POLICY_KEYS
        if unknown_policy:
            raise ValueError(
                f"Unsupported execution_policy keys: {sorted(unknown_policy)}"
            )
        for key, value in self.execution_policy.items():
            if key in {"planning_enabled", "stream", "capability_discovery_enabled"}:
                if not isinstance(value, bool):
                    raise TypeError(f"execution_policy.{key} must be a boolean.")
            elif key in {"max_tool_rounds", "max_plan_steps"}:
                if isinstance(value, bool) or not isinstance(value, int) or value < 1:
                    raise ValueError(
                        f"execution_policy.{key} must be a positive integer."
                    )
            elif key == "max_model_tools":
                if (
                    isinstance(value, bool)
                    or not isinstance(value, int)
                    or value < 1
                    or value > 200
                ):
                    raise ValueError(
                        "execution_policy.max_model_tools must be an integer between 1 and 200."
                    )
        object.__setattr__(self, "execution_policy", dict(self.execution_policy))

        if not isinstance(self.metadata, dict):
            raise TypeError("metadata must be a dictionary.")
        object.__setattr__(self, "metadata", dict(self.metadata))

    def to_dict(self) -> dict[str, Any]:
        from dataclasses import asdict

        return {
            "agent_id": self.agent_id,
            "name": self.name,
            "description": self.description,
            "version": self.version,
            "system_prompt": self.system_prompt,
            "capabilities": list(self.capabilities),
            "tags": list(self.tags),
            "allowed_tools": (
                None if self.allowed_tools is None else list(self.allowed_tools)
            ),
            "denied_tools": list(self.denied_tools),
            "risk_ceiling": self.risk_ceiling,
            "tool_permissions": dict(self.tool_permissions),
            "default_tool_permission": self.default_tool_permission,
            "allowed_agents": (
                None if self.allowed_agents is None else list(self.allowed_agents)
            ),
            "memory_scope": self.memory_scope,
            "memory_scope_id": self.memory_scope_id,
            "model_settings": (
                None if self.model_settings is None else asdict(self.model_settings)
            ),
            "execution_policy": dict(self.execution_policy),
            "metadata": dict(self.metadata),
        }

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> "AgentProfile":
        if not isinstance(data, dict):
            raise TypeError("Agent profile must be a dictionary.")
        allowed_fields = set(cls.__dataclass_fields__)
        unknown = set(data) - allowed_fields
        if unknown:
            raise ValueError(f"Unknown agent profile fields: {sorted(unknown)}")
        values = dict(data)
        model_settings = values.get("model_settings")
        if isinstance(model_settings, dict):
            values["model_settings"] = ModelSettings(**model_settings)
        return cls(**values)


@dataclass(frozen=True)
class AgentMessage:
    """One redacted, auditable message between agents."""

    sender: str
    recipient: str
    content: str
    message_id: str = field(default_factory=lambda: str(uuid4()))
    kind: str = "message"
    task_id: str | None = None
    correlation_id: str | None = None
    created_at: datetime = field(default_factory=lambda: datetime.now(timezone.utc))
    metadata: dict[str, Any] = field(default_factory=dict)

    def __post_init__(self) -> None:
        for field_name in ("sender", "recipient"):
            value = getattr(self, field_name)
            if not isinstance(value, str) or not value.strip():
                raise ValueError(f"{field_name} must be a non-empty string.")
            object.__setattr__(self, field_name, value.strip())
        if not isinstance(self.message_id, str) or not self.message_id.strip():
            raise ValueError("message_id must be a non-empty string.")
        if not isinstance(self.content, str) or not self.content.strip():
            raise ValueError("Message content cannot be empty.")
        if len(self.content) > _MAX_MESSAGE_CHARS:
            raise ValueError(
                f"Message content cannot exceed {_MAX_MESSAGE_CHARS} characters."
            )
        if not isinstance(self.kind, str) or self.kind not in _MESSAGE_KINDS:
            raise ValueError(
                "Message kind must be one of "
                + ", ".join(sorted(_MESSAGE_KINDS))
                + "."
            )
        for field_name in ("task_id", "correlation_id"):
            value = getattr(self, field_name)
            if value is not None and (
                not isinstance(value, str) or not value.strip()
            ):
                raise ValueError(f"{field_name} must be a non-empty string or None.")
        if not isinstance(self.metadata, dict):
            raise TypeError("Message metadata must be a dictionary.")
        object.__setattr__(self, "metadata", dict(self.metadata))

    def to_dict(self) -> dict[str, Any]:
        return {
            "message_id": self.message_id,
            "sender": self.sender,
            "recipient": self.recipient,
            "content": self.content,
            "kind": self.kind,
            "task_id": self.task_id,
            "correlation_id": self.correlation_id,
            "created_at": self.created_at.isoformat(),
            "metadata": dict(self.metadata),
        }


@dataclass
class AgentExecutionResult:
    """Result returned by an agent executor for one delegated task."""

    agent_id: str
    success: bool
    task_id: str | None = None
    output: str | None = None
    error: str | None = None
    observability: dict[str, Any] = field(default_factory=dict)
    workspace_dir: str | None = None
    metadata: dict[str, Any] = field(default_factory=dict)

    def __post_init__(self) -> None:
        if not isinstance(self.agent_id, str) or not self.agent_id.strip():
            raise ValueError("agent_id must be a non-empty string.")
        if not isinstance(self.success, bool):
            raise TypeError("success must be a boolean.")
        if not isinstance(self.observability, dict):
            raise TypeError("observability must be a dictionary.")
        if not isinstance(self.metadata, dict):
            raise TypeError("metadata must be a dictionary.")

    def to_dict(self) -> dict[str, Any]:
        return {
            "agent_id": self.agent_id,
            "success": self.success,
            "task_id": self.task_id,
            "output": self.output,
            "error": self.error,
            "observability": dict(self.observability),
            "workspace_dir": self.workspace_dir,
            "metadata": dict(self.metadata),
        }
