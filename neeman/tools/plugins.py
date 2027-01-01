"""Declarative plugin system for NE'EMAN tools.

A plugin is a local directory containing a strict ``plugin.json`` manifest and
a Python entry module. Both the plugin and every tool it contributes must
declare permission, risk level, side effects, timeout and idempotency
semantics. The plugin-level declarations act as a safety envelope: permission
can only tighten, risk can only rise, side effects are unioned, timeout can
only shrink and idempotency is combined with logical AND.

Installed plugins register standard ``ToolDefinition`` objects through the
tool lifecycle manager, so the existing permission policy, approval flow,
executor and audit trail apply unchanged. Entrypoints are confined to the
plugin directory (no traversal, symlinks, junctions or reparse points), and
undeclared handlers/verifiers are rejected fail-closed.
"""

from __future__ import annotations

import hashlib
import importlib.util
import json
import math
import os
import re
import sys
import threading
import uuid
from dataclasses import dataclass, field, replace
from pathlib import Path
from typing import Any, Callable

from neeman.tools.base import ToolDefinition, ToolHandler, normalize_tool_labels
from neeman.tools.lifecycle import ToolLifecycleManager, ToolLifecycleState
from neeman.tools.registry import ToolRegistry
from neeman.tools.sdk import ToolManifest, define_tool


_PLUGIN_NAME_PATTERN = re.compile(r"^[A-Za-z][A-Za-z0-9_.-]{0,63}$")
_VERSION_PATTERN = re.compile(r"^\d+\.\d+\.\d+(?:[-+][0-9A-Za-z.-]+)?$")
_PERMISSIONS = {"allow", "require_approval", "deny"}
_RISK_ORDER = {"low": 1, "medium": 2, "high": 3, "critical": 4}
_FILE_ATTRIBUTE_REPARSE_POINT = 0x400
_MAX_TOOLS_PER_PLUGIN = 64

_PLUGIN_REQUIRED_FIELDS = {
    "name",
    "version",
    "description",
    "entrypoint",
    "permission",
    "risk_level",
    "side_effects",
    "timeout_seconds",
    "idempotent",
    "tools",
}
_PLUGIN_OPTIONAL_FIELDS = {"capabilities", "tags"}
_PLUGIN_ALL_FIELDS = _PLUGIN_REQUIRED_FIELDS | _PLUGIN_OPTIONAL_FIELDS


class PluginError(RuntimeError):
    """Plugin discovery, validation, loading or lifecycle failure (fail-closed)."""


def _normalize_string_list(value: Any, field_name: str) -> tuple[str, ...]:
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


def _validate_relative_entrypoint(entrypoint: Any) -> str:
    if not isinstance(entrypoint, str) or not entrypoint.strip():
        raise ValueError("entrypoint must be a non-empty relative .py path.")
    value = entrypoint.strip()
    if "\x00" in value or "\\" in value or ":" in value:
        raise ValueError(
            "entrypoint must be a relative POSIX-style path inside the plugin directory."
        )
    if value.startswith("/"):
        raise ValueError("entrypoint must be relative to the plugin directory.")
    parts = value.split("/")
    if any(part in ("", ".", "..") for part in parts):
        raise ValueError("entrypoint cannot contain empty, '.', or '..' segments.")
    if not parts[-1].endswith(".py") or len(parts[-1]) <= 3:
        raise ValueError("entrypoint must reference a .py file.")
    return "/".join(parts)


def _is_reparse_or_symlink(path: str) -> bool:
    try:
        info = os.lstat(path)
    except OSError:
        return True
    if os.path.islink(path):
        return True
    attributes = getattr(info, "st_file_attributes", 0)
    return bool(attributes & _FILE_ATTRIBUTE_REPARSE_POINT)


@dataclass(frozen=True, kw_only=True)
class PluginManifest:
    """Strict declaration for a local NE'EMAN plugin."""

    name: str
    version: str
    description: str
    entrypoint: str
    permission: str
    risk_level: str
    side_effects: tuple[str, ...]
    timeout_seconds: float
    idempotent: bool
    tools: tuple[ToolManifest, ...]
    capabilities: tuple[str, ...] = ()
    tags: tuple[str, ...] = ()

    def __post_init__(self) -> None:
        if not isinstance(self.name, str) or not _PLUGIN_NAME_PATTERN.match(
            self.name.strip()
        ):
            raise ValueError(
                "Plugin name must start with a letter and contain only letters, "
                "digits, '_', '.', or '-' (max 64 chars)."
            )
        object.__setattr__(self, "name", self.name.strip())

        if not isinstance(self.version, str) or not _VERSION_PATTERN.match(
            self.version.strip()
        ):
            raise ValueError("Plugin version must be a semantic version like 1.0.0.")
        object.__setattr__(self, "version", self.version.strip())

        if not isinstance(self.description, str) or not self.description.strip():
            raise ValueError("Plugin description cannot be empty.")

        object.__setattr__(
            self, "entrypoint", _validate_relative_entrypoint(self.entrypoint)
        )

        if not isinstance(self.permission, str) or self.permission not in _PERMISSIONS:
            raise ValueError(
                "Plugin permission must be one of allow, require_approval, deny."
            )
        if (
            not isinstance(self.risk_level, str)
            or self.risk_level not in _RISK_ORDER
        ):
            raise ValueError(
                "Plugin risk_level must be one of low, medium, high, critical."
            )
        object.__setattr__(
            self,
            "side_effects",
            _normalize_string_list(self.side_effects, "Plugin side_effects"),
        )
        if (
            isinstance(self.timeout_seconds, bool)
            or not isinstance(self.timeout_seconds, (int, float))
            or not math.isfinite(self.timeout_seconds)
            or self.timeout_seconds <= 0
        ):
            raise ValueError("Plugin timeout_seconds must be a positive finite number.")
        object.__setattr__(self, "timeout_seconds", float(self.timeout_seconds))
        if not isinstance(self.idempotent, bool):
            raise TypeError("Plugin idempotent must be a boolean.")

        raw_tools = self.tools
        if not isinstance(raw_tools, (list, tuple)) or not raw_tools:
            raise ValueError("Plugin must declare at least one tool.")
        if len(raw_tools) > _MAX_TOOLS_PER_PLUGIN:
            raise ValueError(
                f"Plugin cannot declare more than {_MAX_TOOLS_PER_PLUGIN} tools."
            )
        parsed_tools: list[ToolManifest] = []
        names: set[str] = set()
        for entry in raw_tools:
            if isinstance(entry, dict):
                manifest = ToolManifest.from_dict(entry)
            elif isinstance(entry, ToolManifest):
                manifest = entry
            else:
                raise TypeError(
                    "Plugin tools must be ToolManifest instances or dictionaries."
                )
            if manifest.name in names:
                raise ValueError(f"Duplicate plugin tool name: {manifest.name}")
            if manifest.requires_process_isolation or manifest.requires_os_sandbox:
                raise ValueError(
                    f"Plugin tool '{manifest.name}' cannot require process isolation "
                    "or an OS sandbox; plugin handlers execute in-process."
                )
            if manifest.requires_workspace:
                raise ValueError(
                    f"Plugin tool '{manifest.name}' cannot require a workspace; "
                    "plugin handlers execute in-process."
                )
            if manifest.resource_limits:
                raise ValueError(
                    f"Plugin tool '{manifest.name}' cannot declare resource_limits; "
                    "plugin handlers execute in-process."
                )
            names.add(manifest.name)
            parsed_tools.append(manifest)
        object.__setattr__(self, "tools", tuple(parsed_tools))
        object.__setattr__(
            self,
            "capabilities",
            tuple(normalize_tool_labels(self.capabilities, "capabilities")),
        )
        object.__setattr__(
            self, "tags", tuple(normalize_tool_labels(self.tags, "tags"))
        )

    def to_dict(self) -> dict[str, Any]:
        return {
            "name": self.name,
            "version": self.version,
            "description": self.description,
            "entrypoint": self.entrypoint,
            "permission": self.permission,
            "risk_level": self.risk_level,
            "side_effects": list(self.side_effects),
            "timeout_seconds": self.timeout_seconds,
            "idempotent": self.idempotent,
            "tools": [tool.to_dict() for tool in self.tools],
            "capabilities": list(self.capabilities),
            "tags": list(self.tags),
        }

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> "PluginManifest":
        if not isinstance(data, dict):
            raise TypeError("Plugin manifest must be a dictionary.")
        unknown = set(data) - _PLUGIN_ALL_FIELDS
        if unknown:
            raise ValueError(f"Unknown plugin manifest fields: {sorted(unknown)}")
        missing = _PLUGIN_REQUIRED_FIELDS - set(data)
        if missing:
            raise ValueError(
                f"Missing required plugin manifest fields: {sorted(missing)}"
            )
        return cls(**data)

    @classmethod
    def from_file(cls, path: str | Path) -> "PluginManifest":
        manifest_path = Path(path)
        try:
            data = json.loads(manifest_path.read_text(encoding="utf-8"))
        except OSError as exc:
            raise ValueError(
                f"Unable to read plugin manifest '{manifest_path}': {exc}"
            ) from exc
        except json.JSONDecodeError as exc:
            raise ValueError(
                f"Plugin manifest '{manifest_path}' is not valid JSON: {exc}"
            ) from exc
        return cls.from_dict(data)


def _effective_tool_manifest(
    plugin: PluginManifest, tool: ToolManifest
) -> ToolManifest:
    permission_rank = {"allow": 0, "require_approval": 1, "deny": 2}
    effective_permission = (
        plugin.permission
        if permission_rank[plugin.permission] >= permission_rank[tool.permission]
        else tool.permission
    )
    effective_risk = (
        plugin.risk_level
        if _RISK_ORDER[plugin.risk_level] >= _RISK_ORDER[tool.risk_level]
        else tool.risk_level
    )
    side_effects: list[str] = []
    for item in (*tool.side_effects, *plugin.side_effects):
        if item not in side_effects:
            side_effects.append(item)
    capabilities: list[str] = []
    for item in (*plugin.capabilities, *tool.capabilities):
        if item not in capabilities:
            capabilities.append(item)
    tags: list[str] = []
    for item in (*tool.tags, *plugin.tags, "plugin", plugin.name):
        if item not in tags:
            tags.append(item)
    return replace(
        tool,
        permission=effective_permission,
        risk_level=effective_risk,
        side_effects=tuple(side_effects),
        timeout_seconds=min(float(tool.timeout_seconds), plugin.timeout_seconds),
        idempotent=bool(tool.idempotent and plugin.idempotent),
        capabilities=tuple(capabilities),
        tags=tuple(tags),
    )


def _validate_plugin_directory(plugin_dir: str | Path) -> str:
    directory = os.path.abspath(str(plugin_dir))
    if not os.path.isdir(directory):
        raise PluginError(f"Plugin directory does not exist: {plugin_dir}")
    if _is_reparse_or_symlink(directory):
        raise PluginError(
            "Plugin directory cannot be a symlink, junction or reparse point."
        )
    return directory


def _validate_manifest_file(directory: str) -> str:
    manifest_path = os.path.join(directory, "plugin.json")
    if not os.path.lexists(manifest_path):
        raise PluginError(f"plugin.json is missing in {directory}")
    if _is_reparse_or_symlink(manifest_path):
        raise PluginError("plugin.json cannot be a symlink or reparse point.")
    if not os.path.isfile(manifest_path):
        raise PluginError("plugin.json must be a regular file.")
    return manifest_path


def _resolve_entrypoint(directory: str, entrypoint: str) -> str:
    current = directory
    parts = entrypoint.split("/")
    for index, part in enumerate(parts):
        current = os.path.join(current, part)
        if not os.path.exists(current):
            raise PluginError(f"Plugin entrypoint is missing: {entrypoint}")
        if _is_reparse_or_symlink(current):
            raise PluginError(
                "Plugin entrypoint cannot contain symlinks, junctions or reparse points."
            )
        if index < len(parts) - 1 and not os.path.isdir(current):
            raise PluginError(f"Plugin entrypoint parent is not a directory: {entrypoint}")
    if not os.path.isfile(current):
        raise PluginError(f"Plugin entrypoint is not a regular file: {entrypoint}")
    real_directory = os.path.normcase(os.path.realpath(directory))
    real_entry = os.path.normcase(os.path.realpath(current))
    if not real_entry.startswith(real_directory + os.path.sep):
        raise PluginError("Plugin entrypoint escapes the plugin directory.")
    return current


def _safe_module_component(value: str) -> str:
    return re.sub(r"[^A-Za-z0-9_]", "_", value)


def _unload_module(module_name: str) -> None:
    sys.modules.pop(module_name, None)


def _load_plugin_module(
    directory: str, entry_path: str, manifest: PluginManifest
) -> tuple[str, dict[str, ToolHandler], dict[str, Callable[..., Any]]]:
    module_name = (
        f"neeman_plugin_{_safe_module_component(manifest.name)}_"
        f"{uuid.uuid4().hex}"
    )
    spec = importlib.util.spec_from_file_location(module_name, entry_path)
    if spec is None or spec.loader is None:
        raise PluginError(
            f"Plugin entrypoint could not be loaded: {manifest.entrypoint}"
        )
    module = importlib.util.module_from_spec(spec)
    sys.modules[module_name] = module
    inserted_path = False
    if directory not in sys.path:
        sys.path.insert(0, directory)
        inserted_path = True
    try:
        try:
            spec.loader.exec_module(module)
        except BaseException as exc:
            if not isinstance(exc, Exception):
                raise
            raise PluginError(
                f"Failed to import plugin '{manifest.name}': "
                f"{type(exc).__name__}: {exc}"
            ) from exc

        handlers = getattr(module, "handlers", None)
        if not isinstance(handlers, dict):
            raise PluginError(
                "Plugin module must define a 'handlers' dictionary mapping tool names to callables."
            )
        declared = {tool.name for tool in manifest.tools}
        if any(not isinstance(name, str) for name in handlers):
            raise PluginError("Plugin handler keys must be strings.")
        if set(handlers) != declared:
            missing = sorted(declared - set(handlers))
            extra = sorted(set(handlers) - declared)
            raise PluginError(
                "Plugin handlers must exactly match declared tools "
                f"(missing={missing}, undeclared={extra})."
            )
        for name, handler in handlers.items():
            if not callable(handler):
                raise PluginError(f"Plugin handler '{name}' is not callable.")

        verifiers = getattr(module, "verifiers", None)
        if verifiers is None:
            verifiers = {}
        if not isinstance(verifiers, dict):
            raise PluginError(
                "Plugin 'verifiers' must be a dictionary when provided."
            )
        unknown_verifiers = set(verifiers) - declared
        if unknown_verifiers:
            raise PluginError(
                "Plugin verifiers reference undeclared tools: "
                + ", ".join(sorted(map(str, unknown_verifiers)))
            )
        for name, verifier in verifiers.items():
            if not callable(verifier):
                raise PluginError(f"Plugin verifier '{name}' is not callable.")
        return module_name, dict(handlers), dict(verifiers)
    except BaseException:
        _unload_module(module_name)
        raise
    finally:
        if inserted_path:
            try:
                sys.path.remove(directory)
            except ValueError:
                pass


@dataclass
class _InstalledPlugin:
    manifest: PluginManifest
    directory: str
    module_name: str
    tools: list[ToolDefinition] = field(default_factory=list)


class PluginManager:
    """Install, discover and uninstall declarative local plugins."""

    def __init__(
        self,
        registry: ToolRegistry,
        *,
        lifecycle_manager: ToolLifecycleManager | None = None,
    ) -> None:
        if not isinstance(registry, ToolRegistry):
            raise TypeError("registry must be a ToolRegistry instance.")
        if lifecycle_manager is not None:
            if not isinstance(lifecycle_manager, ToolLifecycleManager):
                raise TypeError(
                    "lifecycle_manager must be a ToolLifecycleManager or None."
                )
            if lifecycle_manager.registry is not registry:
                raise ValueError(
                    "ToolLifecycleManager must use the same ToolRegistry."
                )
        self.registry = registry
        self.lifecycle_manager = lifecycle_manager
        self._plugins: dict[str, _InstalledPlugin] = {}
        self._lock = threading.RLock()

    def installed_plugins(self) -> tuple[str, ...]:
        with self._lock:
            return tuple(sorted(self._plugins))

    def list_plugins(self) -> list[dict[str, Any]]:
        with self._lock:
            plugins = list(self._plugins.values())
        return [
            {
                "name": record.manifest.name,
                "version": record.manifest.version,
                "description": record.manifest.description,
                "permission": record.manifest.permission,
                "risk_level": record.manifest.risk_level,
                "side_effects": list(record.manifest.side_effects),
                "timeout_seconds": record.manifest.timeout_seconds,
                "idempotent": record.manifest.idempotent,
                "capabilities": list(record.manifest.capabilities),
                "tags": list(record.manifest.tags),
                "tools": [tool.name for tool in record.tools],
            }
            for record in sorted(plugins, key=lambda item: item.manifest.name)
        ]

    def get_manifest(self, name: str) -> PluginManifest:
        if not isinstance(name, str) or not name.strip():
            raise ValueError("Plugin name must be a non-empty string.")
        with self._lock:
            record = self._plugins.get(name)
            if record is None:
                raise KeyError(f"Plugin not installed: {name}")
            return record.manifest

    def install(
        self,
        plugin_dir: str | Path,
        *,
        actor: str = "system",
    ) -> list[ToolDefinition]:
        if not isinstance(actor, str) or not actor.strip():
            raise ValueError("actor must be a non-empty string.")
        actor = actor.strip()
        with self._lock:
            directory = _validate_plugin_directory(plugin_dir)
            manifest_path = _validate_manifest_file(directory)
            try:
                manifest = PluginManifest.from_file(manifest_path)
            except (ValueError, TypeError) as exc:
                raise PluginError(f"Invalid plugin manifest: {exc}") from exc
            if manifest.name in self._plugins:
                raise PluginError(f"Plugin already installed: {manifest.name}")
            for tool_manifest in manifest.tools:
                if self.registry.exists(tool_manifest.name):
                    raise PluginError(
                        f"Failed to install plugin '{manifest.name}': "
                        f"Tool already registered: {tool_manifest.name}"
                    )
                if self.lifecycle_manager is not None:
                    record = self.lifecycle_manager.get_record(tool_manifest.name)
                    if record is not None and record.state != ToolLifecycleState.RETIRED:
                        raise PluginError(
                            f"Failed to install plugin '{manifest.name}': "
                            f"Tool already registered: {tool_manifest.name} "
                            f"(state={record.state.value})"
                        )
            entry_path = _resolve_entrypoint(directory, manifest.entrypoint)
            module_name, handlers, verifiers = _load_plugin_module(
                directory, entry_path, manifest
            )
            registered: list[str] = []
            try:
                tools: list[ToolDefinition] = []
                for tool_manifest in manifest.tools:
                    effective = _effective_tool_manifest(manifest, tool_manifest)
                    tools.append(
                        define_tool(
                            handlers[tool_manifest.name],
                            effective,
                            postcondition_verifier=verifiers.get(tool_manifest.name),
                        )
                    )
                for tool in tools:
                    if self.lifecycle_manager is not None:
                        self.lifecycle_manager.register(
                            tool,
                            source=f"plugin:{manifest.name}",
                            actor=actor,
                        )
                    else:
                        self.registry.register(tool)
                    registered.append(tool.name)
            except BaseException as exc:
                for name in reversed(registered):
                    try:
                        if self.lifecycle_manager is not None:
                            self.lifecycle_manager.unregister(
                                name,
                                reason=f"Plugin '{manifest.name}' installation rollback",
                            )
                        else:
                            self.registry.unregister(name)
                    except Exception:
                        self.registry.unregister(name)
                _unload_module(module_name)
                if not isinstance(exc, Exception):
                    raise
                raise PluginError(
                    f"Failed to install plugin '{manifest.name}': {exc}"
                ) from exc
            self._plugins[manifest.name] = _InstalledPlugin(
                manifest=manifest,
                directory=directory,
                module_name=module_name,
                tools=tools,
            )
            return list(tools)

    def install_all(
        self,
        plugin_dirs: list[str | Path] | tuple[str | Path, ...],
        *,
        actor: str = "system",
    ) -> list[ToolDefinition]:
        if not isinstance(plugin_dirs, (list, tuple)):
            raise TypeError("plugin_dirs must be a list or tuple of paths.")
        installed: list[str] = []
        tools: list[ToolDefinition] = []
        with self._lock:
            try:
                for plugin_dir in plugin_dirs:
                    before = set(self._plugins)
                    new_tools = self.install(plugin_dir, actor=actor)
                    installed.extend(set(self._plugins) - before)
                    tools.extend(new_tools)
            except BaseException:
                for name in reversed(installed):
                    try:
                        self.uninstall(name)
                    except Exception:
                        pass
                raise
        return tools

    def uninstall(
        self,
        name: str,
        *,
        actor: str = "system",
        reason: str | None = None,
    ) -> list[str]:
        if not isinstance(name, str) or not name.strip():
            raise ValueError("Plugin name must be a non-empty string.")
        actor = actor.strip() if isinstance(actor, str) else actor
        if not isinstance(actor, str) or not actor:
            raise ValueError("actor must be a non-empty string.")
        with self._lock:
            record = self._plugins.pop(name, None)
            if record is None:
                raise KeyError(f"Plugin not installed: {name}")
            errors: list[str] = []
            removed: list[str] = []
            detail_reason = reason or f"Plugin '{name}' uninstalled"
            for tool in reversed(record.tools):
                try:
                    if self.lifecycle_manager is not None:
                        self.lifecycle_manager.unregister(
                            tool.name,
                            reason=detail_reason,
                            actor=actor,
                        )
                    else:
                        self.registry.unregister(tool.name)
                    removed.append(tool.name)
                except Exception as exc:
                    if self.registry.exists(tool.name):
                        self.registry.unregister(tool.name)
                    if isinstance(exc, ValueError) and "already retired" in str(exc):
                        removed.append(tool.name)
                    else:
                        errors.append(f"{tool.name}: {exc}")
            _unload_module(record.module_name)
            if errors:
                raise PluginError(
                    f"Plugin '{name}' uninstall encountered errors: "
                    + "; ".join(errors)
                )
            return list(reversed(removed))

    def close(self) -> None:
        errors: list[str] = []
        with self._lock:
            for name in list(self._plugins):
                try:
                    self.uninstall(name)
                except Exception as exc:
                    errors.append(str(exc))
        if errors:
            raise PluginError("Plugin manager close encountered errors: " + "; ".join(errors))

    def __enter__(self) -> "PluginManager":
        return self

    def __exit__(self, exc_type, exc, tb) -> None:
        try:
            self.close()
        except PluginError:
            if exc_type is None:
                raise


def discover_plugin_directories(root: str | Path) -> list[str]:
    """Return sorted plugin directories containing plugin.json under ``root``."""
    directory = os.path.abspath(str(root))
    if not os.path.isdir(directory):
        raise PluginError(f"Plugin root directory does not exist: {root}")
    if _is_reparse_or_symlink(directory):
        raise PluginError(
            "Plugin root directory cannot be a symlink, junction or reparse point."
        )
    found: list[str] = []
    try:
        entries = sorted(os.listdir(directory))
    except OSError as exc:
        raise PluginError(f"Unable to list plugin root directory: {exc}") from exc
    for entry in entries:
        candidate = os.path.join(directory, entry)
        if not os.path.isdir(candidate):
            continue
        has_manifest = os.path.exists(os.path.join(candidate, "plugin.json"))
        if not has_manifest:
            continue
        if _is_reparse_or_symlink(candidate):
            raise PluginError(
                f"Plugin directory for '{entry}' cannot be a symlink, junction or reparse point."
            )
        found.append(candidate)
    return found
