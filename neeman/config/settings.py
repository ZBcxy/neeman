
import math

from dataclasses import asdict, dataclass, field, is_dataclass
from typing import Any


SENSITIVE_FIELD_NAMES = {
    "api_key",
    "apikey",
    "secret",
    "secret_key",
    "client_secret",
    "access_token",
    "refresh_token",
    "auth_token",
    "password",
    "passwd",
    "credential",
    "credentials",
    "private_key",
}


def reject_sensitive_fields(data: Any, path: str = "root") -> None:
    """递归检查配置数据，拒绝敏感字段，包括 dataclass 动态属性。"""

    if is_dataclass(data) and not isinstance(data, type):
        reject_sensitive_fields(vars(data), path)

    elif isinstance(data, dict):
        for key, value in data.items():
            if isinstance(key, str):
                normalized = key.strip().lower().replace("-", "_")

                if normalized in SENSITIVE_FIELD_NAMES:
                    raise ValueError(
                        f"Sensitive configuration field is forbidden: "
                        f"{path}.{key}"
                    )

            reject_sensitive_fields(value, f"{path}.{key}")

    elif isinstance(data, (list, tuple)):
        for index, value in enumerate(data):
            reject_sensitive_fields(value, f"{path}[{index}]")


@dataclass
class AppSettings:
    name: str = "NE'EMAN"
    version: str = "0.1.0"
    environment: str = "development"

    def __post_init__(self):
        if not isinstance(self.name, str) or not self.name.strip():
            raise ValueError("Application name cannot be empty.")

        if not isinstance(self.version, str) or not self.version.strip():
            raise ValueError("Application version cannot be empty.")

        if self.environment not in {
            "development",
            "testing",
            "production",
        }:
            raise ValueError(
                f"Invalid environment: {self.environment}"
            )


@dataclass
class ModelSettings:
    # protocol selects the wire format, not the model vendor.
    protocol: str = "openai-compatible"
    model: str = "gpt-4o"
    # Deprecated compatibility field; never controls protocol routing.
    provider: str | None = None
    temperature: float = 0.7
    max_tokens: int = 4096
    timeout: float = 60.0
    base_url: str | None = None

    def __post_init__(self):
        supported_protocols = {"openai-compatible", "anthropic"}

        if self.protocol not in supported_protocols:
            raise ValueError(
                f"Unsupported model protocol: {self.protocol}"
            )

        if self.provider is not None and (
            not isinstance(self.provider, str) or not self.provider.strip()
        ):
            raise ValueError("Legacy provider must be a non-empty string.")

        if not isinstance(self.model, str) or not self.model.strip():
            raise ValueError("Model name cannot be empty.")

        if isinstance(self.temperature, bool) or not isinstance(
            self.temperature, (int, float)
        ):
            raise TypeError("Temperature must be a number.")

        if not 0 <= self.temperature <= 2:
            raise ValueError(
                "Temperature must be between 0 and 2."
            )

        if (
            isinstance(self.max_tokens, bool)
            or not isinstance(self.max_tokens, int)
            or self.max_tokens <= 0
        ):
            raise ValueError("max_tokens must be a positive integer.")

        if (
            isinstance(self.timeout, bool)
            or not isinstance(self.timeout, (int, float))
            or not math.isfinite(self.timeout)
            or self.timeout <= 0
        ):
            raise ValueError("timeout must be a positive number.")

        if self.base_url is not None and (
            not isinstance(self.base_url, str)
            or not self.base_url.strip()
        ):
            raise ValueError("base_url cannot be empty.")


@dataclass
class RuntimeSettings:
    max_tool_rounds: int = 8
    stream: bool = True
    planning_enabled: bool = True
    max_plan_steps: int = 12
    max_replans: int = 2
    max_step_attempts: int = 2
    max_parallel_plan_steps: int = 1
    max_plan_step_duration_seconds: float = 300.0
    max_plan_total_duration_seconds: float = 1800.0
    isolate_plan_step_workspaces: bool = False
    plan_workspace_root: str | None = None
    context_budget_tokens: int = 12000
    context_keep_recent_messages: int = 8
    capability_discovery_enabled: bool = True
    max_model_tools: int = 24

    def __post_init__(self):
        if (
            isinstance(self.max_tool_rounds, bool)
            or not isinstance(self.max_tool_rounds, int)
            or self.max_tool_rounds <= 0
        ):
            raise ValueError(
                "max_tool_rounds must be a positive integer."
            )

        if not isinstance(self.stream, bool):
            raise TypeError("stream must be a boolean.")

        if not isinstance(self.planning_enabled, bool):
            raise TypeError("planning_enabled must be a boolean.")

        for name in ("max_plan_steps", "max_replans", "max_step_attempts",
                     "max_parallel_plan_steps", "context_budget_tokens", "context_keep_recent_messages"):
            value = getattr(self, name)
            if (
                isinstance(value, bool)
                or not isinstance(value, int)
                or value < 1
            ):
                raise ValueError(f"{name} must be a positive integer.")
        if self.max_parallel_plan_steps > 8:
            raise ValueError("max_parallel_plan_steps cannot exceed 8.")
        if not isinstance(self.capability_discovery_enabled, bool):
            raise TypeError("capability_discovery_enabled must be a boolean.")
        if (
            isinstance(self.max_model_tools, bool)
            or not isinstance(self.max_model_tools, int)
            or self.max_model_tools < 1
        ):
            raise ValueError("max_model_tools must be a positive integer.")
        if self.max_model_tools > 200:
            raise ValueError("max_model_tools cannot exceed 200.")
        if not isinstance(self.isolate_plan_step_workspaces, bool):
            raise TypeError("isolate_plan_step_workspaces must be a boolean.")
        if self.plan_workspace_root is not None and (
            not isinstance(self.plan_workspace_root, str)
            or not self.plan_workspace_root.strip()
        ):
            raise ValueError("plan_workspace_root must be a non-empty path or None.")
        for duration_name in ("max_plan_step_duration_seconds", "max_plan_total_duration_seconds"):
            duration = getattr(self, duration_name)
            if (
                isinstance(duration, bool)
                or not isinstance(duration, (int, float))
                or not math.isfinite(duration)
                or duration <= 0
            ):
                raise ValueError(f"{duration_name} must be a positive finite number.")


@dataclass
class SecuritySettings:
    default_tool_permission: str = "require_approval"
    approval_required_tools: list[str] = field(
        default_factory=list
    )

    def __post_init__(self):
        allowed_permissions = {
            "allow",
            "require_approval",
            "deny",
        }

        if self.default_tool_permission not in allowed_permissions:
            raise ValueError(
                "Invalid default tool permission: "
                f"{self.default_tool_permission}"
            )

        if not isinstance(self.approval_required_tools, list):
            raise TypeError(
                "approval_required_tools must be a list."
            )

        if any(
            not isinstance(name, str) or not name.strip()
            for name in self.approval_required_tools
        ):
            raise ValueError(
                "Approval-required tool names must be non-empty strings."
            )

        if len(set(self.approval_required_tools)) != len(
            self.approval_required_tools
        ):
            raise ValueError(
                "Duplicate approval-required tool names."
            )


@dataclass
class StorageSettings:
    database: str = "data/neeman.db"

    def __post_init__(self):
        if not isinstance(self.database, str) or not self.database.strip():
            raise ValueError("Database path cannot be empty.")


@dataclass
class Settings:
    app: AppSettings = field(default_factory=AppSettings)
    model: ModelSettings = field(default_factory=ModelSettings)
    runtime: RuntimeSettings = field(default_factory=RuntimeSettings)
    security: SecuritySettings = field(
        default_factory=SecuritySettings
    )
    storage: StorageSettings = field(default_factory=StorageSettings)

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> "Settings":
        if not isinstance(data, dict):
            raise TypeError("Settings data must be a dictionary.")

        reject_sensitive_fields(data)

        allowed_sections = {
            "app",
            "model",
            "runtime",
            "security",
            "storage",
        }

        unknown_sections = set(data) - allowed_sections

        if unknown_sections:
            raise ValueError(
                f"Unknown settings sections: {sorted(unknown_sections)}"
            )

        section_classes = {
            "app": AppSettings,
            "model": ModelSettings,
            "runtime": RuntimeSettings,
            "security": SecuritySettings,
            "storage": StorageSettings,
        }

        sections = {}

        for name, section_class in section_classes.items():
            values = data.get(name, {})

            if not isinstance(values, dict):
                raise TypeError(
                    f"Settings section '{name}' must be a dictionary."
                )

            allowed_fields = set(section_class.__dataclass_fields__)
            unknown_fields = set(values) - allowed_fields

            if unknown_fields:
                raise ValueError(
                    f"Unknown fields in '{name}': "
                    f"{sorted(unknown_fields)}"
                )

            sections[name] = section_class(**values)

        return cls(**sections)

    def to_dict(self) -> dict[str, Any]:
        """将配置对象转换为字典，并检查敏感字段。"""

        # 检查整个对象，包括 dataclass 动态属性。
        reject_sensitive_fields(self)

        return asdict(self)
