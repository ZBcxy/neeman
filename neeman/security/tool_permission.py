
from dataclasses import dataclass
from enum import Enum
from typing import Any


class ToolPermission(str, Enum):
    """工具权限等级。"""

    ALLOW = "allow"
    REQUIRE_APPROVAL = "require_approval"
    DENY = "deny"


@dataclass(frozen=True)
class PermissionDecision:
    """统一权限检查结果。"""

    tool_name: str
    permission: ToolPermission
    allowed: bool
    requires_approval: bool
    reason: str

    def to_dict(self) -> dict[str, Any]:
        return {
            "tool_name": self.tool_name,
            "permission": self.permission.value,
            "allowed": self.allowed,
            "requires_approval": self.requires_approval,
            "reason": self.reason,
        }


class ToolPermissionPolicy:
    """Neeman 工具统一权限策略。"""

    def __init__(
        self,
        default_permission: ToolPermission = ToolPermission.REQUIRE_APPROVAL,
        tool_permissions: dict[str, ToolPermission] | None = None,
    ):
        if not isinstance(default_permission, ToolPermission):
            raise TypeError(
                "default_permission must be a ToolPermission."
            )

        if tool_permissions is None:
            tool_permissions = {}

        if not isinstance(tool_permissions, dict):
            raise TypeError(
                "tool_permissions must be a dictionary."
            )

        for name, permission in tool_permissions.items():
            if not isinstance(name, str) or not name.strip():
                raise ValueError(
                    "Tool names must be non-empty strings."
                )

            if not isinstance(permission, ToolPermission):
                raise TypeError(
                    f"Invalid permission for tool: {name}"
                )

        self.default_permission = default_permission
        self.tool_permissions = dict(tool_permissions)

    def check(self, tool_name: str) -> PermissionDecision:
        """检查指定工具的权限。"""

        if not isinstance(tool_name, str) or not tool_name.strip():
            raise ValueError("Tool name cannot be empty.")

        permission = self.tool_permissions.get(
            tool_name,
            self.default_permission,
        )

        if permission == ToolPermission.ALLOW:
            return PermissionDecision(
                tool_name=tool_name,
                permission=permission,
                allowed=True,
                requires_approval=False,
                reason="Tool execution is explicitly allowed.",
            )

        if permission == ToolPermission.REQUIRE_APPROVAL:
            return PermissionDecision(
                tool_name=tool_name,
                permission=permission,
                allowed=True,
                requires_approval=True,
                reason="User approval is required before execution.",
            )

        return PermissionDecision(
            tool_name=tool_name,
            permission=permission,
            allowed=False,
            requires_approval=False,
            reason="Tool execution is explicitly denied.",
        )

    def set_permission(
        self,
        tool_name: str,
        permission: ToolPermission,
    ) -> None:
        """设置指定工具的权限。"""

        if not isinstance(tool_name, str) or not tool_name.strip():
            raise ValueError("Tool name cannot be empty.")

        if not isinstance(permission, ToolPermission):
            raise TypeError(
                "permission must be a ToolPermission."
            )

        self.tool_permissions[tool_name] = permission

    def remove_permission(self, tool_name: str) -> bool:
        """移除单个工具的自定义权限，恢复默认策略。"""

        if not isinstance(tool_name, str) or not tool_name.strip():
            raise ValueError("Tool name cannot be empty.")

        return self.tool_permissions.pop(tool_name, None) is not None

    def list_permissions(self) -> dict[str, str]:
        """返回当前显式配置的工具权限。"""

        return {
            name: permission.value
            for name, permission in self.tool_permissions.items()
        }
