"""Per-agent isolation: tool registries, permissions, workspaces and memory scope."""

from __future__ import annotations

import os
import re
import shutil
import stat
import threading
import uuid
from pathlib import Path
from typing import Any

from neeman.agents.models import AgentProfile
from neeman.security import ToolPermission, ToolPermissionPolicy
from neeman.tools.registry import ToolRegistry


_AGENT_ID_PATTERN = re.compile(r"^[A-Za-z][A-Za-z0-9_.-]{0,47}$")
_RISK_ORDER = {"low": 1, "medium": 2, "high": 3, "critical": 4}
_PERMISSION_ORDER = {
    ToolPermission.ALLOW: 0,
    ToolPermission.REQUIRE_APPROVAL: 1,
    ToolPermission.DENY: 2,
}
_FILE_ATTRIBUTE_REPARSE_POINT = 0x400


class AgentIsolationError(PermissionError):
    """Agent isolation boundary could not be satisfied (fail-closed)."""


def _is_reparse_or_symlink(path: str) -> bool:
    try:
        info = os.lstat(path)
    except OSError:
        return True
    if os.path.islink(path):
        return True
    return bool(
        getattr(info, "st_file_attributes", 0) & _FILE_ATTRIBUTE_REPARSE_POINT
    )


class AgentIsolationPolicy:
    """Enforce per-agent tool, permission, workspace and memory boundaries."""

    def __init__(self, workspace_root: str | Path) -> None:
        root = os.path.abspath(os.fspath(workspace_root))
        if os.path.lexists(root):
            if _is_reparse_or_symlink(root):
                raise AgentIsolationError(
                    "Agent workspace root cannot be a symlink, junction or reparse point."
                )
            if not os.path.isdir(root):
                raise AgentIsolationError(
                    f"Agent workspace root is not a directory: {workspace_root}"
                )
        self.workspace_root = root
        self._workspaces: dict[str, str] = {}
        self._lock = threading.RLock()

    def workspace_for(self, agent_id: str) -> str:
        """Return a private workspace directory dedicated to one agent."""
        if not isinstance(agent_id, str) or not _AGENT_ID_PATTERN.match(agent_id):
            raise AgentIsolationError(f"Invalid agent_id for workspace isolation: {agent_id}")
        with self._lock:
            existing = self._workspaces.get(agent_id)
            if existing is not None and os.path.isdir(existing):
                return existing
            safe_id = re.sub(r"[^A-Za-z0-9_.-]", "_", agent_id)
            leaf_name = f"agent-{safe_id}-{uuid.uuid4().hex}"
            path = _create_private_leaf(self.workspace_root, leaf_name)
            self._workspaces[agent_id] = path
            return path

    def cleanup(self) -> None:
        with self._lock:
            for path in self._workspaces.values():
                shutil.rmtree(path, ignore_errors=True)
            self._workspaces.clear()

    def build_tool_registry(
        self,
        source_registry: ToolRegistry,
        profile: AgentProfile,
    ) -> ToolRegistry:
        if not isinstance(source_registry, ToolRegistry):
            raise TypeError("source_registry must be a ToolRegistry instance.")
        if not isinstance(profile, AgentProfile):
            raise TypeError("profile must be an AgentProfile instance.")
        source_by_name = {
            tool.name: tool for tool in source_registry.list_tools()
        }
        explicit_allowlist = profile.allowed_tools is not None
        if explicit_allowlist:
            missing = [
                name for name in profile.allowed_tools if name not in source_by_name
            ]
            if missing:
                raise AgentIsolationError(
                    f"Agent '{profile.agent_id}' references unavailable tools: "
                    + ", ".join(sorted(missing))
                )
            candidates = [source_by_name[name] for name in profile.allowed_tools]
        else:
            candidates = source_registry.list_tools()

        isolated = ToolRegistry()
        ceiling_rank = (
            _RISK_ORDER[profile.risk_ceiling]
            if profile.risk_ceiling is not None
            else None
        )
        for tool in candidates:
            if tool.name in profile.denied_tools:
                continue
            if tool.declared_permission == "deny":
                if explicit_allowlist:
                    raise AgentIsolationError(
                        f"Agent '{profile.agent_id}' cannot be granted denied tool "
                        f"'{tool.name}'."
                    )
                continue
            if ceiling_rank is not None:
                risk_rank = _RISK_ORDER.get(tool.risk_level)
                if risk_rank is None or risk_rank > ceiling_rank:
                    if explicit_allowlist:
                        raise AgentIsolationError(
                            f"Agent '{profile.agent_id}' tool '{tool.name}' exceeds "
                            f"risk_ceiling={profile.risk_ceiling}."
                        )
                    continue
            isolated.register(tool)
        return isolated

    def build_permission_policy(
        self,
        profile: AgentProfile,
        base_policy: ToolPermissionPolicy | None,
    ) -> ToolPermissionPolicy:
        if not isinstance(profile, AgentProfile):
            raise TypeError("profile must be an AgentProfile instance.")
        if base_policy is None:
            base_policy = ToolPermissionPolicy(
                default_permission=ToolPermission.REQUIRE_APPROVAL
            )
        elif not isinstance(base_policy, ToolPermissionPolicy):
            raise TypeError("base_policy must be a ToolPermissionPolicy or None.")

        def stricter(first: ToolPermission, second: ToolPermission) -> ToolPermission:
            return first if _PERMISSION_ORDER[first] >= _PERMISSION_ORDER[second] else second

        parent_default = base_policy.default_permission
        agent_default = (
            ToolPermission(profile.default_tool_permission)
            if profile.default_tool_permission is not None
            else ToolPermission.ALLOW
        )
        effective_default = stricter(parent_default, agent_default)
        tool_permissions: dict[str, ToolPermission] = {}
        names = set(base_policy.tool_permissions) | set(profile.tool_permissions)
        for tool_name in names:
            parent_effective = base_policy.tool_permissions.get(
                tool_name, parent_default
            )
            if tool_name in profile.tool_permissions:
                agent_permission = ToolPermission(
                    profile.tool_permissions[tool_name]
                )
            else:
                agent_permission = agent_default
            tool_permissions[tool_name] = stricter(
                parent_effective, agent_permission
            )
        return ToolPermissionPolicy(
            default_permission=effective_default,
            tool_permissions=tool_permissions,
        )

    @staticmethod
    def memory_binding(
        profile: AgentProfile,
        *,
        has_memory_manager: bool,
    ) -> tuple[str | None, str | None]:
        if not has_memory_manager:
            return None, None
        if profile.memory_scope is not None:
            return profile.memory_scope, profile.memory_scope_id
        return "agent", profile.agent_id

    @staticmethod
    def agent_allowed(sender: AgentProfile, target_agent_id: str) -> bool:
        if sender.allowed_agents is None:
            return True
        return target_agent_id in sender.allowed_agents


def _create_private_leaf(root: str, leaf_name: str) -> str:
    """Create a unique private directory below a verified private root."""
    if os.name != "nt":
        required_dirfd_support = (
            getattr(os, "O_DIRECTORY", 0)
            and getattr(os, "O_NOFOLLOW", 0)
            and os.open in getattr(os, "supports_dir_fd", set())
            and os.mkdir in getattr(os, "supports_dir_fd", set())
        )
        if not required_dirfd_support:
            raise AgentIsolationError(
                "Secure POSIX workspace creation requires O_DIRECTORY, "
                "O_NOFOLLOW and dir_fd support; refusing unsafe fallback."
            )
        directory_flags = os.O_RDONLY | os.O_DIRECTORY
        nofollow = os.O_NOFOLLOW
        path = Path(root)
        fd = os.open(path.anchor, directory_flags)
        try:
            for component in path.parts[1:]:
                parent_stat = os.fstat(fd)
                parent_mode = stat.S_IMODE(parent_stat.st_mode)
                parent_is_root_sticky = (
                    parent_stat.st_uid == 0
                    and bool(parent_stat.st_mode & stat.S_ISVTX)
                )
                if parent_stat.st_uid not in {0, os.getuid()} or (
                    parent_mode & 0o022 and not parent_is_root_sticky
                ):
                    raise AgentIsolationError(
                        "Agent workspace path has an ancestor writable by an untrusted user."
                    )
                try:
                    os.mkdir(component, mode=0o700, dir_fd=fd)
                except FileExistsError:
                    pass
                try:
                    child_fd = os.open(
                        component, directory_flags | nofollow, dir_fd=fd
                    )
                except OSError as exc:
                    raise AgentIsolationError(
                        "Agent workspace root cannot contain symlinks or non-directories."
                    ) from exc
                os.close(fd)
                fd = child_fd
            root_stat = os.fstat(fd)
            if root_stat.st_uid != os.getuid():
                raise AgentIsolationError(
                    "Agent workspace root must be owned by the current user."
                )
            root_mode = stat.S_IMODE(root_stat.st_mode)
            if root_mode & 0o077:
                raise AgentIsolationError(
                    "Agent workspace root must not be accessible by group or other users."
                )
            if root_mode & 0o700 != 0o700:
                raise AgentIsolationError(
                    "Agent workspace root must grant the owner read, write and execute access."
                )
            os.mkdir(leaf_name, mode=0o700, dir_fd=fd)
            try:
                leaf_fd = os.open(
                    leaf_name, directory_flags | nofollow, dir_fd=fd
                )
                try:
                    os.fchmod(leaf_fd, 0o700)
                    leaf_stat = os.fstat(leaf_fd)
                    if (
                        leaf_stat.st_uid != os.getuid()
                        or stat.S_IMODE(leaf_stat.st_mode) & 0o077
                    ):
                        raise AgentIsolationError(
                            "Agent workspace permissions could not be secured."
                        )
                finally:
                    os.close(leaf_fd)
            except BaseException:
                os.rmdir(leaf_name, dir_fd=fd)
                raise
            return os.path.join(root, leaf_name)
        finally:
            os.close(fd)

    from neeman.security.windows_workspace import (
        create_private_plan_step_workspace,
    )

    return str(
        create_private_plan_step_workspace(Path(root), leaf_name)
    )
