import math
import re
from dataclasses import dataclass, field
from typing import Any, Callable, Awaitable


_TOOL_VERSION_PATTERN = re.compile(
    r"^\d+\.\d+\.\d+(?:[-+][0-9A-Za-z.-]+)?$"
)
_DECLARED_PERMISSIONS = {"allow", "require_approval", "deny"}
_MAX_TOOL_LABELS = 32
_MAX_TOOL_LABEL_LENGTH = 64


def normalize_tool_labels(value: Any, field_name: str) -> list[str]:
    """Validate and canonicalize capability/tag labels."""
    if value is None:
        return []
    if not isinstance(value, (list, tuple)):
        raise TypeError(f"{field_name} must be a list or tuple of strings.")
    normalized: list[str] = []
    for item in value:
        if not isinstance(item, str) or not item.strip():
            raise ValueError(
                f"{field_name} must contain only non-empty strings."
            )
        label = item.strip().lower()
        if len(label) > _MAX_TOOL_LABEL_LENGTH:
            raise ValueError(
                f"{field_name} entries cannot exceed "
                f"{_MAX_TOOL_LABEL_LENGTH} characters."
            )
        if label not in normalized:
            normalized.append(label)
    if len(normalized) > _MAX_TOOL_LABELS:
        raise ValueError(
            f"{field_name} cannot contain more than {_MAX_TOOL_LABELS} entries."
        )
    return normalized


@dataclass
class ToolResult:
    """统一的工具执行结果。"""

    success: bool
    output: Any = None
    error: str | None = None
    verified: bool | None = None
    verification_error: str | None = None

    def to_dict(self) -> dict:
        return {
            "success": self.success,
            "output": self.output,
            "error": self.error,
            "verified": self.verified,
            "verification_error": self.verification_error,
        }


ToolHandler = Callable[
    [dict[str, Any]],
    ToolResult | Awaitable[ToolResult],
]


@dataclass
class ToolDefinition:
    """工具定义：描述工具能力、参数结构和执行入口。"""

    name: str
    description: str
    parameters: dict[str, Any]
    handler: ToolHandler = field(repr=False)
    requires_process_isolation: bool = False
    postcondition_verifier: Callable[[dict[str, Any], ToolResult], bool | str | Awaitable[bool | str]] | None = field(default=None, repr=False)
    risk_level: str = "unclassified"
    side_effects: list[str] = field(default_factory=list)
    concurrency_safe: bool = False
    resource_limits: dict[str, int] = field(default_factory=dict)
    # Append new options to preserve the positional constructor contract.
    requires_os_sandbox: bool = False
    version: str = "1.0.0"
    timeout_seconds: float | None = None
    idempotent: bool = False
    # Declarative permission is a floor, never a way to bypass policy.
    # None means legacy/unspecified declaration.
    declared_permission: str | None = None
    # Capability metadata used by capability discovery / model tool selection.
    capabilities: list[str] = field(default_factory=list)
    tags: list[str] = field(default_factory=list)
    # Declares that the tool must receive an explicit per-step workspace
    # (working directory/env boundary; not an OS filesystem sandbox).
    requires_workspace: bool = False

    def __post_init__(self):
        if not self.name or not self.name.strip():
            raise ValueError("Tool name cannot be empty.")

        if not self.description or not self.description.strip():
            raise ValueError("Tool description cannot be empty.")

        if not callable(self.handler):
            raise TypeError("Tool handler must be callable.")

        if not isinstance(self.parameters, dict):
            raise TypeError("Tool parameters must be a dictionary.")

        if not isinstance(self.requires_process_isolation, bool):
            raise TypeError("requires_process_isolation must be a boolean.")
        if not isinstance(self.requires_os_sandbox, bool):
            raise TypeError("requires_os_sandbox must be a boolean.")
        if self.requires_os_sandbox and not self.requires_process_isolation:
            raise ValueError(
                "requires_os_sandbox=True also requires requires_process_isolation=True."
            )
        if self.risk_level not in {"low", "medium", "high", "critical", "unclassified"}:
            raise ValueError("risk_level must be low, medium, high, critical, or unclassified.")
        if not isinstance(self.side_effects, list) or any(
            not isinstance(item, str) or not item.strip()
            for item in self.side_effects
        ):
            raise TypeError("side_effects must be a list of non-empty strings.")
        if not isinstance(self.concurrency_safe, bool):
            raise TypeError("concurrency_safe must be a boolean.")
        if self.concurrency_safe and self.side_effects:
            raise ValueError(
                "Tools with declared side effects cannot be marked concurrency_safe."
            )
        if not isinstance(self.resource_limits, dict):
            raise TypeError("resource_limits must be a dictionary.")
        allowed_limits = {
            "cpu_seconds", "address_space_bytes", "file_size_bytes", "open_files",
            "job_cpu_seconds", "job_memory_bytes",
        }
        unknown_limits = set(self.resource_limits) - allowed_limits
        if unknown_limits:
            raise ValueError(f"Unsupported resource limits: {sorted(unknown_limits)}")
        for limit_name, limit_value in self.resource_limits.items():
            if (isinstance(limit_value, bool) or not isinstance(limit_value, int)
                    or limit_value <= 0):
                raise ValueError(f"{limit_name} must be a positive integer.")
        if self.resource_limits and not self.requires_process_isolation:
            raise ValueError(
                "resource_limits require requires_process_isolation=True."
            )
        if self.postcondition_verifier is not None and not callable(self.postcondition_verifier):
            raise TypeError("postcondition_verifier must be callable or None.")
        if not isinstance(self.version, str) or not _TOOL_VERSION_PATTERN.match(
            self.version.strip()
        ):
            raise ValueError(
                "version must be a semantic version like 1.0.0."
            )
        if self.timeout_seconds is not None:
            if (
                isinstance(self.timeout_seconds, bool)
                or not isinstance(self.timeout_seconds, (int, float))
                or not math.isfinite(self.timeout_seconds)
                or self.timeout_seconds <= 0
            ):
                raise ValueError(
                    "timeout_seconds must be a positive finite number or None."
                )
        if not isinstance(self.idempotent, bool):
            raise TypeError("idempotent must be a boolean.")
        if self.declared_permission is not None:
            if (
                not isinstance(self.declared_permission, str)
                or self.declared_permission not in _DECLARED_PERMISSIONS
            ):
                raise ValueError(
                    "declared_permission must be allow, require_approval, deny, or None."
                )
        self.capabilities = normalize_tool_labels(
            self.capabilities, "capabilities"
        )
        self.tags = normalize_tool_labels(self.tags, "tags")
        if not isinstance(self.requires_workspace, bool):
            raise TypeError("requires_workspace must be a boolean.")
        if self.requires_workspace and not self.requires_process_isolation:
            raise ValueError(
                "requires_workspace=True also requires requires_process_isolation=True."
            )
