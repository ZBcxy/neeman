"""Model Context Protocol (MCP) stdio integration for NE'EMAN tools.

MCP servers are external processes speaking JSON-RPC 2.0 over stdin/stdout.
Every server must declare permission, risk level, side effects, timeout and
idempotency semantics up front; discovered tools inherit those declarations
and are registered as ordinary ``ToolDefinition`` objects so the existing
permission policy, approval flow, executor sandbox and audit trail apply
unchanged.

The client is intentionally dependency-free and fail-closed: malformed
frames, oversized responses, protocol errors, crashes and timeouts terminate
the server process and surface a failed tool result instead of continuing in
an unknown state. Server secrets are never stored in configuration; only
explicitly named environment variables are forwarded from the host process.
"""

from __future__ import annotations

import asyncio
import hashlib
import json
import math
import os
import queue
import re
import shutil
import subprocess
import threading
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from jsonschema import Draft202012Validator
from jsonschema.exceptions import SchemaError

from neeman.tools.base import ToolDefinition, ToolResult, normalize_tool_labels
from neeman.tools.lifecycle import ToolLifecycleManager
from neeman.tools.registry import ToolRegistry


DEFAULT_PROTOCOL_VERSION = "2024-11-05"
SUPPORTED_PROTOCOL_VERSIONS = frozenset(
    {"2024-11-05", "2025-03-26", "2025-06-18"}
)
DEFAULT_MAX_RESPONSE_BYTES = 1_048_576
MAX_RESPONSE_BYTES_LIMIT = 64 * 1024 * 1024
_MAX_REMOTE_TOOLS = 256
_MAX_LIST_PAGES = 64
_MAX_TOOL_NAME_LENGTH = 64
_MAX_DESCRIPTION_LENGTH = 1024

_SERVER_NAME_PATTERN = re.compile(r"^[A-Za-z][A-Za-z0-9_-]{0,31}$")
_ENV_KEY_PATTERN = re.compile(r"^[A-Za-z_][A-Za-z0-9_]*$")
_TOOL_NAME_SAFE_PATTERN = re.compile(r"[^A-Za-z0-9_-]+")
_PERMISSIONS = {"allow", "require_approval", "deny"}
_RISK_LEVELS = {"low", "medium", "high", "critical"}
_SAFE_ENV_KEYS = (
    "PATH",
    "PATHEXT",
    "SYSTEMROOT",
    "WINDIR",
    "COMSPEC",
    "OS",
    "NUMBER_OF_PROCESSORS",
    "PROCESSOR_ARCHITECTURE",
    "PROCESSOR_IDENTIFIER",
    "LANG",
    "LC_ALL",
    "TZ",
)
_REQUIRED_FIELDS = {
    "name",
    "command",
    "permission",
    "risk_level",
    "side_effects",
    "timeout_seconds",
    "idempotent",
}
_OPTIONAL_FIELDS = {
    "enabled",
    "version",
    "cwd",
    "env_keys",
    "allowed_tools",
    "denied_tools",
    "capabilities",
    "tags",
    "protocol_version",
    "max_response_bytes",
}
_ALL_FIELDS = _REQUIRED_FIELDS | _OPTIONAL_FIELDS


class McpError(RuntimeError):
    """MCP configuration, transport or protocol failure (fail-closed)."""


class McpRemoteError(McpError):
    """A JSON-RPC error response returned by the MCP server."""


def _normalize_string_sequence(
    value: Any, field_name: str, *, allow_empty: bool = True
) -> tuple[str, ...]:
    if not isinstance(value, (list, tuple)):
        raise TypeError(f"{field_name} must be a list or tuple of strings.")
    result: list[str] = []
    for item in value:
        if not isinstance(item, str) or not item.strip():
            raise ValueError(f"{field_name} must contain only non-empty strings.")
        normalized = item.strip()
        if normalized not in result:
            result.append(normalized)
    if not allow_empty and not result:
        raise ValueError(f"{field_name} must contain at least one entry.")
    return tuple(result)


@dataclass(frozen=True, kw_only=True)
class McpServerConfig:
    """Explicit, auditable declaration for one MCP stdio server."""

    name: str
    command: tuple[str, ...]
    permission: str
    risk_level: str
    side_effects: tuple[str, ...]
    timeout_seconds: float
    idempotent: bool
    enabled: bool = True
    version: str = "1.0.0"
    cwd: str | None = None
    env_keys: tuple[str, ...] = ()
    allowed_tools: tuple[str, ...] = ()
    denied_tools: tuple[str, ...] = ()
    capabilities: tuple[str, ...] = ()
    tags: tuple[str, ...] = ()
    protocol_version: str = DEFAULT_PROTOCOL_VERSION
    max_response_bytes: int = DEFAULT_MAX_RESPONSE_BYTES

    def __post_init__(self) -> None:
        if not isinstance(self.name, str) or not _SERVER_NAME_PATTERN.match(
            self.name.strip()
        ):
            raise ValueError(
                "MCP server name must start with a letter and contain only "
                "letters, digits, '_' or '-' (max 32 chars)."
            )
        object.__setattr__(self, "name", self.name.strip())

        if isinstance(self.command, str):
            raise TypeError(
                "command must be a list of arguments; shell command strings are rejected."
            )
        command = _normalize_string_sequence(
            self.command, "command", allow_empty=False
        )
        if any("\x00" in part or "\r" in part or "\n" in part for part in command):
            raise ValueError("command entries cannot contain control characters.")
        object.__setattr__(self, "command", command)

        if not isinstance(self.permission, str) or self.permission not in _PERMISSIONS:
            raise ValueError(
                "permission must be one of allow, require_approval, deny."
            )
        if not isinstance(self.risk_level, str) or self.risk_level not in _RISK_LEVELS:
            raise ValueError(
                "risk_level must be one of low, medium, high, critical."
            )
        object.__setattr__(
            self,
            "side_effects",
            _normalize_string_sequence(self.side_effects, "side_effects"),
        )
        if (
            isinstance(self.timeout_seconds, bool)
            or not isinstance(self.timeout_seconds, (int, float))
            or not math.isfinite(self.timeout_seconds)
            or self.timeout_seconds <= 0
        ):
            raise ValueError("timeout_seconds must be a positive finite number.")
        object.__setattr__(self, "timeout_seconds", float(self.timeout_seconds))
        if not isinstance(self.idempotent, bool):
            raise TypeError("idempotent must be a boolean.")
        if not isinstance(self.enabled, bool):
            raise TypeError("enabled must be a boolean.")

        if not isinstance(self.version, str) or not self.version.strip():
            raise ValueError("version must be a non-empty string.")
        object.__setattr__(self, "version", self.version.strip())

        if self.cwd is not None:
            if not isinstance(self.cwd, str) or not self.cwd.strip():
                raise ValueError("cwd must be a non-empty path or None.")
            object.__setattr__(self, "cwd", self.cwd.strip())

        env_keys = _normalize_string_sequence(self.env_keys, "env_keys")
        normalized_env_keys: list[str] = []
        for key in env_keys:
            if not _ENV_KEY_PATTERN.match(key):
                raise ValueError(f"Invalid environment variable name: {key}")
            if key.upper().startswith("NEEMAN_"):
                raise ValueError(
                    "NEEMAN_* environment variables cannot be forwarded to MCP servers."
                )
            normalized_env_keys.append(key)
        object.__setattr__(self, "env_keys", tuple(normalized_env_keys))

        allowed = _normalize_string_sequence(
            self.allowed_tools, "allowed_tools"
        )
        denied = _normalize_string_sequence(self.denied_tools, "denied_tools")
        overlap = set(allowed) & set(denied)
        if overlap:
            raise ValueError(
                f"allowed_tools and denied_tools overlap: {sorted(overlap)}"
            )
        object.__setattr__(self, "allowed_tools", allowed)
        object.__setattr__(self, "denied_tools", denied)
        object.__setattr__(
            self, "capabilities", tuple(
                normalize_tool_labels(self.capabilities, "capabilities")
            )
        )
        object.__setattr__(
            self, "tags", tuple(normalize_tool_labels(self.tags, "tags"))
        )

        if (
            not isinstance(self.protocol_version, str)
            or self.protocol_version
            not in SUPPORTED_PROTOCOL_VERSIONS
        ):
            raise ValueError(
                "protocol_version must be one of "
                + ", ".join(sorted(SUPPORTED_PROTOCOL_VERSIONS))
            )
        if (
            isinstance(self.max_response_bytes, bool)
            or not isinstance(self.max_response_bytes, int)
            or self.max_response_bytes <= 0
            or self.max_response_bytes > MAX_RESPONSE_BYTES_LIMIT
        ):
            raise ValueError(
                "max_response_bytes must be a positive integer no larger than 64 MiB."
            )

    def to_dict(self) -> dict[str, Any]:
        return {
            "name": self.name,
            "command": list(self.command),
            "permission": self.permission,
            "risk_level": self.risk_level,
            "side_effects": list(self.side_effects),
            "timeout_seconds": self.timeout_seconds,
            "idempotent": self.idempotent,
            "enabled": self.enabled,
            "version": self.version,
            "cwd": self.cwd,
            "env_keys": list(self.env_keys),
            "allowed_tools": list(self.allowed_tools),
            "denied_tools": list(self.denied_tools),
            "capabilities": list(self.capabilities),
            "tags": list(self.tags),
            "protocol_version": self.protocol_version,
            "max_response_bytes": self.max_response_bytes,
        }

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> "McpServerConfig":
        if not isinstance(data, dict):
            raise TypeError("MCP server configuration must be a dictionary.")
        unknown = set(data) - _ALL_FIELDS
        if unknown:
            raise ValueError(
                f"Unknown MCP server configuration fields: {sorted(unknown)}"
            )
        missing = _REQUIRED_FIELDS - set(data)
        if missing:
            raise ValueError(
                f"Missing required MCP server configuration fields: {sorted(missing)}"
            )
        return cls(**data)

    @classmethod
    def from_file(cls, path: str | Path) -> "McpServerConfig":
        try:
            data = json.loads(Path(path).read_text(encoding="utf-8"))
        except OSError as exc:
            raise ValueError(f"Unable to read MCP config '{path}': {exc}") from exc
        except json.JSONDecodeError as exc:
            raise ValueError(f"MCP config '{path}' is not valid JSON: {exc}") from exc
        return cls.from_dict(data)


def load_mcp_server_configs(path: str | Path) -> list[McpServerConfig]:
    """Load one or more server declarations from a JSON file."""
    try:
        data = json.loads(Path(path).read_text(encoding="utf-8"))
    except OSError as exc:
        raise ValueError(f"Unable to read MCP config '{path}': {exc}") from exc
    except json.JSONDecodeError as exc:
        raise ValueError(f"MCP config '{path}' is not valid JSON: {exc}") from exc
    if isinstance(data, list):
        entries = data
    elif isinstance(data, dict):
        unknown = set(data) - {"servers"}
        if unknown:
            raise ValueError(f"Unknown MCP config fields: {sorted(unknown)}")
        entries = data.get("servers")
        if not isinstance(entries, list):
            raise TypeError("MCP config 'servers' must be a list.")
    else:
        raise TypeError("MCP config root must be a JSON object or list.")
    configs: list[McpServerConfig] = []
    names: set[str] = set()
    for entry in entries:
        config = McpServerConfig.from_dict(entry)
        if config.name in names:
            raise ValueError(f"Duplicate MCP server name: {config.name}")
        names.add(config.name)
        configs.append(config)
    return configs


def mcp_tool_name(server_name: str, remote_name: str) -> str:
    """Map an MCP server/tool pair to a provider-safe deterministic tool name.

    When sanitization alters the remote name, a short digest suffix is added
    so distinct MCP names (for example ``a.b`` and ``a b``) cannot collide.
    """
    safe_server = _TOOL_NAME_SAFE_PATTERN.sub("_", server_name)
    safe_remote = _TOOL_NAME_SAFE_PATTERN.sub("_", remote_name)
    candidate = f"mcp_{safe_server}_{safe_remote}"
    if safe_remote == remote_name and len(candidate) <= _MAX_TOOL_NAME_LENGTH:
        return candidate
    digest = hashlib.sha256(
        f"{server_name}\x00{remote_name}".encode("utf-8")
    ).hexdigest()[:10]
    suffix = f"_{digest}"
    return candidate[: _MAX_TOOL_NAME_LENGTH - len(suffix)] + suffix


class _McpTransport:
    """Line-delimited JSON-RPC transport with a bounded reader thread."""

    def __init__(self, config: McpServerConfig, environment: dict[str, str]):
        self._config = config
        self._environment = environment
        self._process: subprocess.Popen | None = None
        self._reader_thread: threading.Thread | None = None
        self._messages: queue.Queue = queue.Queue()
        self._write_lock = threading.Lock()
        self._closed = False

    @property
    def is_running(self) -> bool:
        return self._process is not None and self._process.poll() is None

    def start(self) -> None:
        if self._process is not None:
            raise McpError("MCP transport is already started.")
        config = self._config
        cwd = config.cwd
        if cwd is not None and not os.path.isdir(cwd):
            raise McpError(f"MCP server cwd does not exist: {cwd}")
        executable = config.command[0]
        if shutil.which(executable) is None and not os.path.isfile(executable):
            raise McpError(
                f"MCP server executable could not be resolved: {executable}"
            )
        creationflags = getattr(subprocess, "CREATE_NO_WINDOW", 0) if os.name == "nt" else 0
        try:
            self._process = subprocess.Popen(
                list(config.command),
                stdin=subprocess.PIPE,
                stdout=subprocess.PIPE,
                stderr=subprocess.DEVNULL,
                cwd=cwd,
                env=self._environment,
                bufsize=-1,
                creationflags=creationflags,
            )
        except OSError as exc:
            raise McpError(f"Failed to start MCP server '{config.name}': {exc}") from exc
        self._reader_thread = threading.Thread(
            target=self._read_loop,
            name=f"neeman-mcp-reader-{config.name}",
            daemon=True,
        )
        self._reader_thread.start()

    def _read_loop(self) -> None:
        stdout = self._process.stdout if self._process is not None else None
        if stdout is None:
            return
        limit = self._config.max_response_bytes
        try:
            while True:
                line = stdout.readline(limit + 1)
                if not line:
                    self._messages.put(("eof", None))
                    return
                if len(line) > limit and not line.endswith(b"\n"):
                    self._messages.put(
                        ("protocol_error", "MCP server response exceeded the size limit.")
                    )
                    return
                try:
                    text = line.decode("utf-8").strip()
                except UnicodeDecodeError:
                    self._messages.put(
                        ("protocol_error", "MCP server sent non-UTF-8 data.")
                    )
                    return
                if not text:
                    continue
                try:
                    message = json.loads(text)
                except json.JSONDecodeError:
                    self._messages.put(
                        ("protocol_error", "MCP server sent malformed JSON.")
                    )
                    return
                if not isinstance(message, dict):
                    self._messages.put(
                        ("protocol_error", "MCP server response must be a JSON object.")
                    )
                    return
                if "method" in message:
                    if "id" in message and message["id"] is not None:
                        self._send_server_error(message["id"])
                    continue
                self._messages.put(("message", message))
        except (OSError, ValueError):
            if not self._closed:
                self._messages.put(("eof", None))

    def _send_server_error(self, request_id: Any) -> None:
        payload = {
            "jsonrpc": "2.0",
            "id": request_id,
            "error": {
                "code": -32601,
                "message": "Method not supported by NE'EMAN MCP client.",
            },
        }
        try:
            self.send(payload)
        except McpError:
            pass

    def send(self, payload: dict[str, Any]) -> None:
        process = self._process
        if process is None or process.stdin is None or process.poll() is not None:
            raise McpError("MCP server is not running.")
        data = (
            json.dumps(payload, ensure_ascii=True, allow_nan=False) + "\n"
        ).encode("utf-8")
        with self._write_lock:
            try:
                process.stdin.write(data)
                process.stdin.flush()
            except (OSError, ValueError) as exc:
                raise McpError(f"Failed to write to MCP server: {exc}") from exc

    def receive(self, timeout: float) -> tuple[str, Any]:
        try:
            return self._messages.get(timeout=timeout)
        except queue.Empty:
            raise McpError("MCP server response timed out.") from None

    def stop(self) -> None:
        self._closed = True
        process = self._process
        if process is None:
            return
        try:
            if process.stdin is not None:
                process.stdin.close()
        except OSError:
            pass
        if process.poll() is None:
            process.terminate()
            try:
                process.wait(timeout=2.0)
            except subprocess.TimeoutExpired:
                process.kill()
                try:
                    process.wait(timeout=2.0)
                except subprocess.TimeoutExpired:
                    pass
        for stream in (process.stdout, process.stdin):
            if stream is not None:
                try:
                    stream.close()
                except OSError:
                    pass
        self._process = None


class McpStdioClient:
    """Synchronous MCP JSON-RPC client for one configured server."""

    def __init__(
        self,
        config: McpServerConfig,
        *,
        env: dict[str, str] | None = None,
    ) -> None:
        if not isinstance(config, McpServerConfig):
            raise TypeError("config must be an McpServerConfig instance.")
        self.config = config
        self._environment = self._build_environment(env if env is not None else os.environ)
        self._transport: _McpTransport | None = None
        self._request_lock = threading.Lock()
        self._next_id = 0
        self._broken: str | None = None
        self.server_capabilities: dict[str, Any] = {}
        self.server_info: dict[str, Any] = {}

    def _build_environment(self, source: Any) -> dict[str, str]:
        env: dict[str, str] = {}
        for key in _SAFE_ENV_KEYS:
            value = source.get(key)
            if value is None and os.name == "nt":
                value = source.get(key.title()) or source.get(key.lower())
            if isinstance(value, str):
                env[key] = value
        for key in self.config.env_keys:
            value = source.get(key)
            if value is not None:
                if not isinstance(value, str):
                    raise McpError(
                        f"Environment value for {key} must be a string."
                    )
                env[key] = value
        return env

    @property
    def is_running(self) -> bool:
        return self._transport is not None and self._transport.is_running

    def _fail(self, message: str) -> McpError:
        self._broken = message
        if self._transport is not None:
            self._transport.stop()
        return McpError(message)

    def start(self) -> None:
        if self._transport is not None:
            raise McpError("MCP client is already started.")
        transport = _McpTransport(self.config, self._environment)
        self._transport = transport
        try:
            transport.start()
            self._initialize()
        except BaseException:
            transport.stop()
            self._transport = None
            self._broken = "MCP client failed to start."
            raise

    def _initialize(self) -> None:
        result = self._request(
            "initialize",
            {
                "protocolVersion": self.config.protocol_version,
                "capabilities": {},
                "clientInfo": {"name": "neeman", "version": "0.1.0"},
            },
            timeout=self.config.timeout_seconds,
        )
        if not isinstance(result, dict):
            raise self._fail("MCP initialize result must be an object.")
        version = result.get("protocolVersion")
        if not isinstance(version, str) or version not in SUPPORTED_PROTOCOL_VERSIONS:
            raise self._fail(
                f"Unsupported MCP protocol version negotiated: {version!r}"
            )
        capabilities = result.get("capabilities")
        if capabilities is not None and not isinstance(capabilities, dict):
            raise self._fail("MCP initialize capabilities must be an object.")
        server_info = result.get("serverInfo")
        if server_info is not None and not isinstance(server_info, dict):
            raise self._fail("MCP initialize serverInfo must be an object.")
        self.server_capabilities = capabilities or {}
        self.server_info = server_info or {}
        self._notify("notifications/initialized")

    def _notify(self, method: str, params: dict[str, Any] | None = None) -> None:
        if self._broken:
            raise McpError(self._broken)
        if self._transport is None:
            raise McpError("MCP client is not started.")
        message: dict[str, Any] = {"jsonrpc": "2.0", "method": method}
        if params is not None:
            message["params"] = params
        try:
            self._transport.send(message)
        except McpError as exc:
            raise self._fail(str(exc)) from exc

    def _request(
        self, method: str, params: dict[str, Any] | None, *, timeout: float
    ) -> Any:
        if self._broken:
            raise McpError(self._broken)
        transport = self._transport
        if transport is None:
            raise McpError("MCP client is not started.")
        if (
            isinstance(timeout, bool)
            or not isinstance(timeout, (int, float))
            or not math.isfinite(timeout)
            or timeout <= 0
        ):
            raise ValueError("MCP request timeout must be a positive finite number.")
        with self._request_lock:
            self._next_id += 1
            request_id = self._next_id
            message: dict[str, Any] = {
                "jsonrpc": "2.0",
                "id": request_id,
                "method": method,
            }
            if params is not None:
                message["params"] = params
            encoded_size = len(
                json.dumps(message, ensure_ascii=True, allow_nan=False).encode("utf-8")
            )
            if encoded_size > self.config.max_response_bytes:
                raise McpError(
                    f"MCP request '{method}' exceeded the configured size limit."
                )
            deadline = time.monotonic() + float(timeout)
            try:
                transport.send(message)
            except McpError as exc:
                raise self._fail(str(exc)) from exc
            while True:
                remaining = deadline - time.monotonic()
                if remaining <= 0:
                    raise self._fail(
                        f"MCP request '{method}' timed out after {timeout}s."
                    )
                try:
                    kind, payload = transport.receive(remaining)
                except McpError:
                    raise self._fail(
                        f"MCP request '{method}' timed out after {timeout}s."
                    )
                if kind == "protocol_error":
                    raise self._fail(str(payload))
                if kind == "eof":
                    raise self._fail(
                        f"MCP server exited while handling '{method}'."
                    )
                response = payload
                if response.get("id") != request_id:
                    continue
                if "error" in response:
                    error = response.get("error")
                    if isinstance(error, dict):
                        code = error.get("code")
                        text = str(error.get("message", "Unknown MCP error"))
                        raise McpRemoteError(f"MCP error {code}: {text}")
                    raise self._fail("MCP server returned a malformed error object.")
                if "result" not in response:
                    raise self._fail(
                        f"MCP response for '{method}' is missing 'result'."
                    )
                return response["result"]

    def list_tools(self, *, timeout: float | None = None) -> list[dict[str, Any]]:
        effective_timeout = float(
            self.config.timeout_seconds if timeout is None else timeout
        )
        tools: list[dict[str, Any]] = []
        cursor: str | None = None
        seen_cursors: set[str] = set()
        for _page in range(_MAX_LIST_PAGES):
            params: dict[str, Any] = {} if cursor is None else {"cursor": cursor}
            result = self._request("tools/list", params, timeout=effective_timeout)
            if not isinstance(result, dict):
                raise self._fail("MCP tools/list result must be an object.")
            page_tools = result.get("tools")
            if not isinstance(page_tools, list):
                raise self._fail("MCP tools/list result must contain a tools list.")
            for item in page_tools:
                if not isinstance(item, dict):
                    raise self._fail("MCP tool entry must be an object.")
                name = item.get("name")
                if not isinstance(name, str) or not name.strip():
                    raise self._fail("MCP tool entry is missing a valid name.")
                schema = item.get("inputSchema")
                if not isinstance(schema, dict):
                    raise self._fail(
                        f"MCP tool '{name}' is missing an inputSchema object."
                    )
                try:
                    Draft202012Validator.check_schema(schema)
                except SchemaError as exc:
                    raise self._fail(
                        f"MCP tool '{name}' has an invalid inputSchema: {exc.message}"
                    ) from exc
                if "type" in schema and schema["type"] != "object":
                    raise self._fail(
                        f"MCP tool '{name}' inputSchema must describe an object."
                    )
                tools.append(item)
                if len(tools) > _MAX_REMOTE_TOOLS:
                    raise self._fail(
                        "MCP server advertised more tools than the allowed limit."
                    )
            next_cursor = result.get("nextCursor")
            if next_cursor is None or next_cursor == "":
                return tools
            if not isinstance(next_cursor, str):
                raise self._fail("MCP nextCursor must be a string.")
            if next_cursor in seen_cursors:
                raise self._fail("MCP tools/list pagination repeated a cursor.")
            seen_cursors.add(next_cursor)
            cursor = next_cursor
        raise self._fail("MCP tools/list pagination exceeded the page limit.")

    def call_tool(
        self,
        remote_name: str,
        arguments: dict[str, Any],
        *,
        timeout: float | None = None,
    ) -> ToolResult:
        if not isinstance(remote_name, str) or not remote_name.strip():
            raise ValueError("MCP remote tool name must be a non-empty string.")
        if not isinstance(arguments, dict):
            raise McpError("MCP tool arguments must be a JSON object.")
        effective_timeout = float(
            self.config.timeout_seconds if timeout is None else timeout
        )
        try:
            result = self._request(
                "tools/call",
                {"name": remote_name, "arguments": arguments},
                timeout=effective_timeout,
            )
        except McpRemoteError as exc:
            return ToolResult(success=False, error=str(exc))
        except McpError as exc:
            raise self._fail(str(exc)) from exc
        if not isinstance(result, dict):
            raise self._fail("MCP tools/call result must be an object.")
        if "isError" in result and not isinstance(result["isError"], bool):
            raise self._fail("MCP tools/call isError must be a boolean.")
        encoded = json.dumps(
            result, ensure_ascii=False, allow_nan=False
        ).encode("utf-8")
        if len(encoded) > self.config.max_response_bytes:
            raise self._fail("MCP tools/call result exceeded the size limit.")
        if result.get("isError") is True:
            text = _extract_text(result) or "MCP tool returned an error."
            return ToolResult(success=False, error=text)
        return ToolResult(success=True, output=result)

    def stop(self) -> None:
        if self._transport is not None:
            self._transport.stop()
            self._transport = None
        self._broken = self._broken or "MCP client is closed."


def _extract_text(result: dict[str, Any]) -> str:
    parts: list[str] = []
    content = result.get("content")
    if isinstance(content, list):
        for item in content:
            if isinstance(item, dict) and item.get("type") == "text":
                text = item.get("text")
                if isinstance(text, str) and text:
                    parts.append(text)
    return "\n".join(parts).strip()


@dataclass
class _McpConnection:
    config: McpServerConfig
    client: McpStdioClient
    tools: list[ToolDefinition] = field(default_factory=list)


class McpToolManager:
    """Connect MCP servers and expose their tools through the NE'EMAN registry."""

    def __init__(
        self,
        registry: ToolRegistry,
        *,
        lifecycle_manager: ToolLifecycleManager | None = None,
        env: dict[str, str] | None = None,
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
        if env is not None and not isinstance(env, dict):
            raise TypeError("env must be a dictionary or None.")
        self.registry = registry
        self.lifecycle_manager = lifecycle_manager
        self._env = None if env is None else dict(env)
        self._connections: dict[str, _McpConnection] = {}

    def connected_servers(self) -> tuple[str, ...]:
        return tuple(sorted(self._connections))

    def list_servers(self) -> list[dict[str, Any]]:
        servers: list[dict[str, Any]] = []
        for name in sorted(self._connections):
            connection = self._connections[name]
            servers.append(
                {
                    "name": name,
                    "protocol_version": connection.config.protocol_version,
                    "permission": connection.config.permission,
                    "risk_level": connection.config.risk_level,
                    "side_effects": list(connection.config.side_effects),
                    "timeout_seconds": connection.config.timeout_seconds,
                    "idempotent": connection.config.idempotent,
                    "capabilities": list(connection.config.capabilities),
                    "tags": list(connection.config.tags),
                    "tools": [tool.name for tool in connection.tools],
                    "server_info": dict(connection.client.server_info),
                }
            )
        return servers

    def _build_tools(
        self,
        config: McpServerConfig,
        client: McpStdioClient,
        remote_tools: list[dict[str, Any]],
    ) -> list[ToolDefinition]:
        selected: list[dict[str, Any]] = []
        allowed = set(config.allowed_tools)
        denied = set(config.denied_tools)
        for item in remote_tools:
            remote_name = item["name"].strip()
            if allowed and remote_name not in allowed:
                continue
            if remote_name in denied:
                continue
            selected.append(item)
        tools: list[ToolDefinition] = []
        used_names: set[str] = set()
        for item in selected:
            remote_name = item["name"].strip()
            tool_name = mcp_tool_name(config.name, remote_name)
            if tool_name in used_names:
                digest = hashlib.sha256(
                    f"{config.name}\x00{remote_name}".encode("utf-8")
                ).hexdigest()[:10]
                prefix = tool_name[: _MAX_TOOL_NAME_LENGTH - len(digest) - 1]
                tool_name = f"{prefix}_{digest}"
            used_names.add(tool_name)
            description = item.get("description")
            if not isinstance(description, str) or not description.strip():
                description = f"MCP tool '{remote_name}' from server '{config.name}'."
            description = description.strip()[:_MAX_DESCRIPTION_LENGTH]
            schema = json.loads(
                json.dumps(item["inputSchema"], ensure_ascii=False, allow_nan=False)
            )
            async def handler(
                arguments: dict[str, Any] | None,
                *,
                _client: McpStdioClient = client,
                _remote_name: str = remote_name,
            ) -> ToolResult:
                try:
                    return await asyncio.to_thread(
                        _client.call_tool,
                        _remote_name,
                        {} if arguments is None else arguments,
                        timeout=config.timeout_seconds,
                    )
                except McpError as exc:
                    return ToolResult(
                        success=False,
                        error=f"MCP tool call failed: {exc}",
                    )

            tools.append(
                ToolDefinition(
                    name=tool_name,
                    description=description,
                    parameters=schema,
                    handler=handler,
                    risk_level=config.risk_level,
                    side_effects=list(config.side_effects),
                    version=config.version,
                    timeout_seconds=config.timeout_seconds,
                    idempotent=config.idempotent,
                    declared_permission=config.permission,
                    capabilities=list(config.capabilities),
                    tags=list(config.tags) + ["mcp", config.name.lower()],
                )
            )
        return tools

    def connect(self, config: McpServerConfig) -> list[ToolDefinition]:
        if not isinstance(config, McpServerConfig):
            raise TypeError("config must be an McpServerConfig instance.")
        if not config.enabled:
            return []
        if config.name in self._connections:
            raise ValueError(f"MCP server already connected: {config.name}")
        client = McpStdioClient(config, env=self._env)
        registered: list[str] = []
        try:
            client.start()
            remote_tools = client.list_tools()
            tools = self._build_tools(config, client, remote_tools)
            for tool in tools:
                if self.lifecycle_manager is not None:
                    self.lifecycle_manager.register(tool, source="mcp")
                else:
                    self.registry.register(tool)
                registered.append(tool.name)
        except BaseException as exc:
            for name in reversed(registered):
                try:
                    if self.lifecycle_manager is not None:
                        self.lifecycle_manager.unregister(
                            name,
                            reason="MCP server connection rollback",
                        )
                    else:
                        self.registry.unregister(name)
                except Exception:
                    self.registry.unregister(name)
            try:
                client.stop()
            except Exception:
                pass
            if not isinstance(exc, Exception):
                raise
            if isinstance(exc, (ValueError, TypeError)):
                raise McpError(
                    f"MCP server '{config.name}' failed to register tools: {exc}"
                ) from exc
            if isinstance(exc, McpError):
                raise
            raise McpError(
                f"MCP server '{config.name}' connection failed: {exc}"
            ) from exc
        self._connections[config.name] = _McpConnection(
            config=config, client=client, tools=tools
        )
        return tools

    def connect_all(self, configs: list[McpServerConfig]) -> list[ToolDefinition]:
        if not isinstance(configs, (list, tuple)):
            raise TypeError("configs must be a list or tuple of McpServerConfig.")
        connected: list[str] = []
        all_tools: list[ToolDefinition] = []
        try:
            for config in configs:
                if not isinstance(config, McpServerConfig):
                    raise TypeError("configs must contain McpServerConfig instances.")
                if not config.enabled:
                    continue
                tools = self.connect(config)
                if config.name in self._connections:
                    connected.append(config.name)
                all_tools.extend(tools)
        except BaseException:
            for name in reversed(connected):
                try:
                    self.disconnect(name)
                except Exception:
                    pass
            raise
        return all_tools

    def disconnect(self, server_name: str) -> list[str]:
        if not isinstance(server_name, str) or not server_name.strip():
            raise ValueError("MCP server name must be a non-empty string.")
        connection = self._connections.pop(server_name, None)
        if connection is None:
            raise KeyError(f"MCP server not connected: {server_name}")
        errors: list[str] = []
        removed: list[str] = []
        for tool in reversed(connection.tools):
            try:
                if self.lifecycle_manager is not None:
                    self.lifecycle_manager.unregister(
                        tool.name,
                        reason=f"MCP server '{server_name}' disconnected",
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
        try:
            connection.client.stop()
        except Exception as exc:
            errors.append(f"client stop: {exc}")
        if errors:
            raise McpError(
                f"MCP server '{server_name}' disconnect encountered errors: "
                + "; ".join(errors)
            )
        return list(reversed(removed))

    def close(self) -> None:
        errors: list[str] = []
        for name in list(self._connections):
            try:
                self.disconnect(name)
            except Exception as exc:
                errors.append(str(exc))
        if errors:
            raise McpError("MCP manager close encountered errors: " + "; ".join(errors))

    def __enter__(self) -> "McpToolManager":
        return self

    def __exit__(self, exc_type, exc, tb) -> None:
        try:
            self.close()
        except McpError:
            if exc_type is None:
                raise
