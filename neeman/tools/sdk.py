"""Declarative Custom Tool SDK for NE'EMAN.

Custom tools must declare permission, risk level, side effects, timeout and
idempotency semantics before they can be registered. The SDK produces standard
``ToolDefinition`` objects so they flow through the existing policy, approval,
sandbox and audit pipeline unchanged.
"""

from __future__ import annotations

import json
import math
import re
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Callable

from jsonschema import Draft202012Validator
from jsonschema.exceptions import SchemaError

from neeman.tools.base import (
    ToolDefinition,
    ToolHandler,
    normalize_tool_labels,
)


_TOOL_NAME_PATTERN = re.compile(r"^[A-Za-z][A-Za-z0-9_.-]{0,63}$")
_VERSION_PATTERN = re.compile(
    r"^\d+\.\d+\.\d+(?:[-+][0-9A-Za-z.-]+)?$"
)
_RISK_LEVELS = {"low", "medium", "high", "critical"}
_PERMISSIONS = {"allow", "require_approval", "deny"}
_ALLOWED_RESOURCE_LIMITS = {
    "cpu_seconds",
    "address_space_bytes",
    "file_size_bytes",
    "open_files",
    "job_cpu_seconds",
    "job_memory_bytes",
}
_REQUIRED_FIELDS = {
    "name",
    "description",
    "parameters",
    "risk_level",
    "side_effects",
    "timeout_seconds",
    "idempotent",
    "permission",
}
_ALL_FIELDS = _REQUIRED_FIELDS | {
    "version",
    "concurrency_safe",
    "requires_process_isolation",
    "requires_os_sandbox",
    "resource_limits",
    "capabilities",
    "tags",
    "requires_workspace",
}


@dataclass(frozen=True, kw_only=True)
class ToolManifest:
    """Declarative manifest for a custom tool.

    ``permission`` documents the tool author's requested permission level.
    Runtime policy remains authoritative and can only be tightened by the
    declaration (``require_approval`` / ``deny``), never loosened.
    """

    name: str
    description: str
    parameters: dict[str, Any]
    risk_level: str
    side_effects: tuple[str, ...]
    timeout_seconds: float
    idempotent: bool
    permission: str
    version: str = "1.0.0"
    concurrency_safe: bool = False
    requires_process_isolation: bool = False
    requires_os_sandbox: bool = False
    resource_limits: dict[str, int] = field(default_factory=dict)
    capabilities: tuple[str, ...] = ()
    tags: tuple[str, ...] = ()
    requires_workspace: bool = False

    def __post_init__(self) -> None:
        if not isinstance(self.name, str) or not _TOOL_NAME_PATTERN.match(
            self.name.strip()
        ):
            raise ValueError(
                "Tool name must start with a letter and contain only "
                "letters, digits, '_', '.', or '-' (max 64 chars)."
            )
        object.__setattr__(self, "name", self.name.strip())

        if not isinstance(self.description, str) or not self.description.strip():
            raise ValueError("Tool description cannot be empty.")

        if not isinstance(self.parameters, dict):
            raise TypeError("Tool parameters must be a JSON Schema object.")
        try:
            Draft202012Validator.check_schema(self.parameters)
        except SchemaError as exc:
            raise ValueError(f"Invalid tool parameter schema: {exc.message}") from exc

        if not isinstance(self.risk_level, str) or self.risk_level not in _RISK_LEVELS:
            raise ValueError(
                "risk_level must be one of low, medium, high, critical."
            )

        side_effects = self.side_effects
        if isinstance(side_effects, (list, tuple)):
            side_effects = tuple(side_effects)
        else:
            raise TypeError(
                "side_effects must be a list or tuple of non-empty strings."
            )
        if any(
            not isinstance(item, str) or not item.strip()
            for item in side_effects
        ):
            raise ValueError(
                "side_effects must contain only non-empty strings."
            )
        object.__setattr__(self, "side_effects", side_effects)

        if (
            isinstance(self.timeout_seconds, bool)
            or not isinstance(self.timeout_seconds, (int, float))
            or not math.isfinite(self.timeout_seconds)
            or self.timeout_seconds <= 0
        ):
            raise ValueError("timeout_seconds must be a positive finite number.")

        if not isinstance(self.idempotent, bool):
            raise TypeError("idempotent must be a boolean.")

        if not isinstance(self.permission, str) or self.permission not in _PERMISSIONS:
            raise ValueError(
                "permission must be one of allow, require_approval, deny."
            )

        if not isinstance(self.version, str) or not _VERSION_PATTERN.match(
            self.version.strip()
        ):
            raise ValueError("version must be a semantic version like 1.0.0.")
        object.__setattr__(self, "version", self.version.strip())

        for field_name in (
            "concurrency_safe",
            "requires_process_isolation",
            "requires_os_sandbox",
        ):
            if not isinstance(getattr(self, field_name), bool):
                raise TypeError(f"{field_name} must be a boolean.")
        if self.requires_os_sandbox and not self.requires_process_isolation:
            raise ValueError(
                "requires_os_sandbox=True also requires requires_process_isolation=True."
            )
        if self.concurrency_safe and side_effects:
            raise ValueError(
                "Tools with declared side effects cannot be marked concurrency_safe."
            )

        if not isinstance(self.resource_limits, dict):
            raise TypeError("resource_limits must be a dictionary.")
        unknown_limits = set(self.resource_limits) - _ALLOWED_RESOURCE_LIMITS
        if unknown_limits:
            raise ValueError(
                f"Unsupported resource limits: {sorted(unknown_limits)}"
            )
        for limit_name, limit_value in self.resource_limits.items():
            if (
                isinstance(limit_value, bool)
                or not isinstance(limit_value, int)
                or limit_value <= 0
            ):
                raise ValueError(f"{limit_name} must be a positive integer.")
        if self.resource_limits and not self.requires_process_isolation:
            raise ValueError(
                "resource_limits require requires_process_isolation=True."
            )
        object.__setattr__(
            self,
            "capabilities",
            tuple(normalize_tool_labels(self.capabilities, "capabilities")),
        )
        object.__setattr__(
            self,
            "tags",
            tuple(normalize_tool_labels(self.tags, "tags")),
        )
        if not isinstance(self.requires_workspace, bool):
            raise TypeError("requires_workspace must be a boolean.")
        if self.requires_workspace and not self.requires_process_isolation:
            raise ValueError(
                "requires_workspace=True also requires requires_process_isolation=True."
            )

    def to_dict(self) -> dict[str, Any]:
        return {
            "name": self.name,
            "description": self.description,
            "parameters": json.loads(json.dumps(self.parameters)),
            "risk_level": self.risk_level,
            "side_effects": list(self.side_effects),
            "timeout_seconds": float(self.timeout_seconds),
            "idempotent": self.idempotent,
            "permission": self.permission,
            "version": self.version,
            "concurrency_safe": self.concurrency_safe,
            "requires_process_isolation": self.requires_process_isolation,
            "requires_os_sandbox": self.requires_os_sandbox,
            "resource_limits": dict(self.resource_limits),
            "capabilities": list(self.capabilities),
            "tags": list(self.tags),
            "requires_workspace": self.requires_workspace,
        }

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> "ToolManifest":
        if not isinstance(data, dict):
            raise TypeError("Tool manifest must be a dictionary.")
        unknown = set(data) - _ALL_FIELDS
        if unknown:
            raise ValueError(
                f"Unknown tool manifest fields: {sorted(unknown)}"
            )
        missing = _REQUIRED_FIELDS - set(data)
        if missing:
            raise ValueError(
                f"Missing required tool manifest fields: {sorted(missing)}"
            )
        return cls(**data)

    @classmethod
    def from_file(cls, path: str | Path) -> "ToolManifest":
        manifest_path = Path(path)
        try:
            data = json.loads(manifest_path.read_text(encoding="utf-8"))
        except OSError as exc:
            raise ValueError(
                f"Unable to read tool manifest '{manifest_path}': {exc}"
            ) from exc
        except json.JSONDecodeError as exc:
            raise ValueError(
                f"Tool manifest '{manifest_path}' is not valid JSON: {exc}"
            ) from exc
        return cls.from_dict(data)


def define_tool(
    handler: ToolHandler,
    manifest: ToolManifest,
    *,
    postcondition_verifier: Callable[
        [dict[str, Any], Any], bool | str | Any
    ] | None = None,
) -> ToolDefinition:
    """Build a runnable ``ToolDefinition`` from a validated manifest."""
    if not callable(handler):
        raise TypeError("Tool handler must be callable.")
    if not isinstance(manifest, ToolManifest):
        raise TypeError("manifest must be a ToolManifest instance.")
    if postcondition_verifier is not None and not callable(postcondition_verifier):
        raise TypeError("postcondition_verifier must be callable or None.")

    return ToolDefinition(
        name=manifest.name,
        description=manifest.description,
        parameters=json.loads(json.dumps(manifest.parameters)),
        handler=handler,
        requires_process_isolation=manifest.requires_process_isolation,
        postcondition_verifier=postcondition_verifier,
        risk_level=manifest.risk_level,
        side_effects=list(manifest.side_effects),
        concurrency_safe=manifest.concurrency_safe,
        resource_limits=dict(manifest.resource_limits),
        requires_os_sandbox=manifest.requires_os_sandbox,
        version=manifest.version,
        timeout_seconds=float(manifest.timeout_seconds),
        idempotent=manifest.idempotent,
        declared_permission=manifest.permission,
        capabilities=list(manifest.capabilities),
        tags=list(manifest.tags),
        requires_workspace=manifest.requires_workspace,
    )


def custom_tool(
    *,
    name: str,
    description: str,
    parameters: dict[str, Any],
    risk_level: str,
    side_effects: list[str] | tuple[str, ...],
    timeout_seconds: float,
    idempotent: bool,
    permission: str,
    version: str = "1.0.0",
    concurrency_safe: bool = False,
    requires_process_isolation: bool = False,
    requires_os_sandbox: bool = False,
    resource_limits: dict[str, int] | None = None,
    capabilities: list[str] | tuple[str, ...] = (),
    tags: list[str] | tuple[str, ...] = (),
    requires_workspace: bool = False,
    postcondition_verifier: Callable[
        [dict[str, Any], Any], bool | str | Any
    ] | None = None,
):
    """Decorator that turns a handler into a declared custom tool."""
    manifest = ToolManifest(
        name=name,
        description=description,
        parameters=parameters,
        risk_level=risk_level,
        side_effects=side_effects,
        timeout_seconds=timeout_seconds,
        idempotent=idempotent,
        permission=permission,
        version=version,
        concurrency_safe=concurrency_safe,
        requires_process_isolation=requires_process_isolation,
        requires_os_sandbox=requires_os_sandbox,
        resource_limits={} if resource_limits is None else resource_limits,
        capabilities=tuple(capabilities),
        tags=tuple(tags),
        requires_workspace=requires_workspace,
    )

    def decorator(handler: ToolHandler) -> ToolDefinition:
        return define_tool(
            handler,
            manifest,
            postcondition_verifier=postcondition_verifier,
        )

    return decorator
