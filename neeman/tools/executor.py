
import asyncio
import inspect
import logging
import math
import time
import multiprocessing
import pickle
import json
import os
import signal
import threading
import shutil
import subprocess
import sys
import sysconfig

from dataclasses import dataclass
from datetime import datetime, timezone
from typing import Any
from uuid import uuid4

from jsonschema import Draft202012Validator
from jsonschema.exceptions import SchemaError

from neeman.tools.audit import AuditRecord, AuditStorage
from neeman.tools.base import ToolResult
from neeman.tools.registry import ToolRegistry
from neeman.tools.sandbox import (
    SANDBOX_MAX_OUTPUT_BYTES,
    SandboxManager,
    cleanup_private_temp_dir,
    create_private_temp_dir,
    sanitize_environment,
)
from neeman.logging.redactor import SecretRedactor


# Bound writable in-memory filesystems even when a tool has no explicit
# resource_limits entry. These are Bubblewrap tmpfs maximum sizes, not
# reservations; the workspace remains separately managed by Runtime.
_BWRAP_ROOT_TMPFS_BYTES = 256 * 1024 * 1024
_BWRAP_TMPDIR_TMPFS_BYTES = 64 * 1024 * 1024


def _absolute_parent_directories(path: str):
    """Yield an absolute path and its parents, excluding the filesystem root."""
    current = os.path.abspath(path)
    values = []
    while current and current != os.path.sep:
        values.append(current)
        current = os.path.dirname(current)
    return values


def _open_directory_nofollow(path: str) -> int:
    """Open an absolute directory by walking every component without following symlinks.

    The returned descriptor pins the directory inode. Bubblewrap can bind the
    inherited ``/proc/self/fd/N`` path, avoiding a path re-resolution race
    between workspace validation and mount setup.
    """
    if not os.path.isabs(path) or os.path.normpath(path) != path:
        raise PermissionError("Workspace path must be absolute and normalized.")
    required = ("O_DIRECTORY", "O_NOFOLLOW")
    if any(not hasattr(os, name) for name in required):
        raise PermissionError("Race-resistant workspace opening is unavailable; execution blocked.")
    flags = os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW | getattr(os, "O_CLOEXEC", 0)
    fd = os.open(os.path.sep, flags)
    try:
        for component in (part for part in path.split(os.path.sep) if part):
            child_fd = os.open(component, flags, dir_fd=fd)
            os.close(fd)
            fd = child_fd
        return fd
    except BaseException:
        os.close(fd)
        raise


def _bubblewrap_readonly_mounts(workspace_dir: str) -> list[str]:
    """Mount only Python runtime roots and the interpreter, not its whole venv."""
    paths = sysconfig.get_paths()
    candidates = set()
    mount_aliases: dict[str, set[str]] = {}
    for key in ("stdlib", "platstdlib", "purelib", "platlib"):
        value = paths.get(key)
        if value and os.path.isdir(value):
            real = os.path.realpath(value)
            candidates.add(real)
            mount_aliases.setdefault(real, set()).add(value)

    # Mount only the multiarch shared-library directory. Mounting sys.prefix or
    # LIBDIR would expose unrelated venv data and, on common Linux layouts, a
    # much larger /usr/lib tree.
    multiarch = sysconfig.get_config_var("MULTIARCH")
    if multiarch:
        for base in ("/lib", "/usr/lib"):
            path = os.path.join(base, multiarch)
            if os.path.isdir(path):
                real = os.path.realpath(path)
                candidates.add(real)
                mount_aliases.setdefault(real, set()).add(path)

    roots = []
    for candidate in sorted(candidates, key=lambda item: (item.count(os.sep), item)):
        if not os.path.isdir(candidate):
            continue
        if any(candidate == root or candidate.startswith(root + os.sep) for root in roots):
            continue
        roots.append(candidate)

    args: list[str] = []
    directories = set()
    for root in roots:
        parent = os.path.dirname(root)
        while parent and parent != os.path.sep:
            directories.add(parent)
            parent = os.path.dirname(parent)
    executable = os.path.realpath(sys.executable)
    for path in (executable, os.path.join(sys.prefix, "pyvenv.cfg")):
        if os.path.isfile(path):
            parent = os.path.dirname(path)
            while parent and parent != os.path.sep:
                directories.add(parent)
                parent = os.path.dirname(parent)
    shared_libraries: list[str] = []
    for key in ("LDLIBRARY", "INSTSONAME"):
        library_name = sysconfig.get_config_var(key)
        if not library_name:
            continue
        for library_dir in {
            sysconfig.get_config_var("LIBDIR"),
            os.path.join(sys.prefix, "lib"),
        }:
            if not library_dir:
                continue
            candidate = os.path.realpath(os.path.join(library_dir, library_name))
            if (
                os.path.isfile(candidate)
                and candidate not in shared_libraries
                and not any(candidate.startswith(root + os.sep) for root in roots)
            ):
                shared_libraries.append(candidate)
                parent = os.path.dirname(candidate)
                while parent and parent != os.path.sep:
                    directories.add(parent)
                    parent = os.path.dirname(parent)
    for directory in sorted(directories, key=lambda item: (item.count(os.sep), item)):
        args.extend(["--dir", directory])
    for root in roots:
        args.extend(["--ro-bind", root, root])
        for alias in sorted(mount_aliases.get(root, ())):
            if alias != root:
                alias_parent = os.path.dirname(alias)
                args.extend(["--dir", alias_parent, "--ro-bind", root, alias])
    if os.path.isfile(executable):
        args.extend(["--ro-bind", executable, executable])
    for shared_library in shared_libraries:
        args.extend(["--ro-bind", shared_library, shared_library])
    pyvenv_cfg = os.path.join(sys.prefix, "pyvenv.cfg")
    if os.path.isfile(pyvenv_cfg):
        args.extend(["--ro-bind", pyvenv_cfg, pyvenv_cfg])

    # The ELF interpreter is resolved before Python starts, so make its exact
    # path available without exposing /lib64 or /lib as whole directories.
    machine = os.uname().machine.lower()
    loader_candidates = {
        "x86_64": (
            "/lib64/ld-linux-x86-64.so.2", "/lib/ld-linux-x86-64.so.2",
            "/lib/ld-musl-x86_64.so.1",
        ),
        "aarch64": ("/lib/ld-linux-aarch64.so.1", "/lib/ld-musl-aarch64.so.1"),
        "armv7l": ("/lib/ld-linux-armhf.so.3",),
        "i386": ("/lib/ld-linux.so.2",),
    }.get(machine, ())
    for loader in loader_candidates:
        if os.path.exists(loader):
            real_loader = os.path.realpath(loader)
            args.extend(["--dir", os.path.dirname(loader), "--ro-bind", real_loader, loader])
            break
    return args


class _WindowsJob:
    """Own a Windows Job Object that kills the worker tree when closed."""

    def __init__(self, resource_limits=None):
        if os.name != "nt":
            raise OSError("Windows Job Objects are only available on Windows.")
        import ctypes
        from ctypes import wintypes

        class IO_COUNTERS(ctypes.Structure):
            _fields_ = [(name, ctypes.c_ulonglong) for name in (
                "ReadOperationCount", "WriteOperationCount", "OtherOperationCount",
                "ReadTransferCount", "WriteTransferCount", "OtherTransferCount",
            )]

        class BASIC_LIMIT(ctypes.Structure):
            _fields_ = [
                ("PerProcessUserTimeLimit", ctypes.c_longlong),
                ("PerJobUserTimeLimit", ctypes.c_longlong),
                ("LimitFlags", wintypes.DWORD),
                ("MinimumWorkingSetSize", ctypes.c_size_t),
                ("MaximumWorkingSetSize", ctypes.c_size_t),
                ("ActiveProcessLimit", wintypes.DWORD),
                ("Affinity", ctypes.c_size_t),
                ("PriorityClass", wintypes.DWORD),
                ("SchedulingClass", wintypes.DWORD),
            ]

        class EXTENDED_LIMIT(ctypes.Structure):
            _fields_ = [
                ("BasicLimitInformation", BASIC_LIMIT),
                ("IoInfo", IO_COUNTERS),
                ("ProcessMemoryLimit", ctypes.c_size_t),
                ("JobMemoryLimit", ctypes.c_size_t),
                ("PeakProcessMemoryUsed", ctypes.c_size_t),
                ("PeakJobMemoryUsed", ctypes.c_size_t),
            ]

        self._ctypes = ctypes
        self._kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
        self._kernel32.CreateJobObjectW.restype = wintypes.HANDLE
        self._kernel32.CreateJobObjectW.argtypes = [ctypes.c_void_p, wintypes.LPCWSTR]
        self._kernel32.SetInformationJobObject.argtypes = [
            wintypes.HANDLE, ctypes.c_int, ctypes.c_void_p, wintypes.DWORD,
        ]
        self._kernel32.OpenProcess.restype = wintypes.HANDLE
        self._kernel32.OpenProcess.argtypes = [wintypes.DWORD, wintypes.BOOL, wintypes.DWORD]
        self._kernel32.AssignProcessToJobObject.argtypes = [wintypes.HANDLE, wintypes.HANDLE]
        self._kernel32.CloseHandle.argtypes = [wintypes.HANDLE]
        self._kernel32.TerminateJobObject.argtypes = [wintypes.HANDLE, wintypes.UINT]
        self.handle = self._kernel32.CreateJobObjectW(None, None)
        if not self.handle:
            raise ctypes.WinError(ctypes.get_last_error())
        self._extended_type = EXTENDED_LIMIT
        info = EXTENDED_LIMIT()
        # JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE: descendants cannot outlive the owner.
        limits = dict(resource_limits or {})
        unsupported = set(limits) - {"job_cpu_seconds", "job_memory_bytes"}
        if unsupported:
            self.close()
            raise ValueError(
                "Windows Job Object supports only job_cpu_seconds and job_memory_bytes; "
                f"unsupported limits: {sorted(unsupported)}"
            )
        flags = 0x00002000  # JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE
        if "job_cpu_seconds" in limits:
            seconds = limits["job_cpu_seconds"]
            if seconds > ((2**63 - 1) // 10_000_000):
                self.close()
                raise ValueError("job_cpu_seconds exceeds the Windows Job Object time range.")
            info.BasicLimitInformation.PerJobUserTimeLimit = seconds * 10_000_000
            flags |= 0x00000004  # JOB_OBJECT_LIMIT_JOB_TIME
        if "job_memory_bytes" in limits:
            memory_bytes = limits["job_memory_bytes"]
            if memory_bytes > (2 ** (ctypes.sizeof(ctypes.c_size_t) * 8) - 1):
                self.close()
                raise ValueError("job_memory_bytes exceeds the platform size range.")
            info.JobMemoryLimit = memory_bytes
            flags |= 0x00000200  # JOB_OBJECT_LIMIT_JOB_MEMORY
        info.BasicLimitInformation.LimitFlags = flags
        if not self._kernel32.SetInformationJobObject(
            self.handle, 9, ctypes.byref(info), ctypes.sizeof(info)
        ):
            error = ctypes.get_last_error()
            self.close()
            raise ctypes.WinError(error)

    def assign(self, pid: int) -> None:
        # PROCESS_SET_QUOTA | PROCESS_TERMINATE | PROCESS_QUERY_LIMITED_INFORMATION
        process_handle = self._kernel32.OpenProcess(0x0100 | 0x0001 | 0x1000, False, pid)
        if not process_handle:
            raise self._ctypes.WinError(self._ctypes.get_last_error())
        try:
            if not self._kernel32.AssignProcessToJobObject(self.handle, process_handle):
                raise self._ctypes.WinError(self._ctypes.get_last_error())
        finally:
            self._kernel32.CloseHandle(process_handle)

    def terminate(self) -> None:
        if self.handle and not self._kernel32.TerminateJobObject(self.handle, 1):
            raise self._ctypes.WinError(self._ctypes.get_last_error())

    def close(self) -> None:
        if getattr(self, "handle", None):
            self._kernel32.CloseHandle(self.handle)
            self.handle = None

def _decode_isolated_worker_response(payload: bytes) -> ToolResult:
    """Decode bounded, non-executable worker IPC and validate its schema."""
    message = json.loads(payload.decode("utf-8"))
    if not isinstance(message, dict) or not isinstance(message.get("ok"), bool):
        raise RuntimeError("Isolated worker returned an invalid response envelope.")
    if not message["ok"]:
        raise RuntimeError(str(message.get("error", "Isolated worker failed.")))
    data = message.get("result")
    if not isinstance(data, dict) or not isinstance(data.get("success"), bool):
        raise RuntimeError("Isolated worker returned an invalid tool result.")
    verified = data.get("verified")
    if verified is not None and not isinstance(verified, bool):
        raise RuntimeError("Isolated worker returned an invalid verification state.")
    for field_name in ("error", "verification_error"):
        if data.get(field_name) is not None and not isinstance(data[field_name], str):
            raise RuntimeError(f"Isolated worker returned an invalid {field_name} field.")
    return ToolResult(
        success=data["success"],
        output=data.get("output"),
        error=data.get("error"),
        verified=verified,
        verification_error=data.get("verification_error"),
    )


def _isolated_tool_worker(
    send_conn,
    handler,
    arguments,
    verifier=None,
    resource_limits=None,
    start_gate=None,
    workspace_dir=None,
    sandbox_temp_dir=None,
    sandbox_env=None,
):
    """Spawn-safe worker entrypoint; handler and verifier share a killable deadline."""
    # Give this worker a dedicated POSIX process group so subprocesses started
    # by a tool inherit a group that the parent can clean up as one unit.
    if os.name != "nt":
        os.setsid()
    try:
        if sandbox_env is not None:
            if not isinstance(sandbox_env, dict) or any(
                not isinstance(key, str) or not isinstance(value, str)
                for key, value in sandbox_env.items()
            ):
                raise ValueError("Sandbox environment must map strings to strings.")
            os.environ.clear()
            os.environ.update(sandbox_env)
        if start_gate is not None and not start_gate.wait(30.0):
            raise RuntimeError("Isolated worker startup authorization timed out.")
        if workspace_dir is not None:
            if not isinstance(workspace_dir, str) or not os.path.isabs(workspace_dir):
                raise ValueError("Isolated workspace must be an absolute path.")
            resolved_workspace = os.path.realpath(workspace_dir)
            if not os.path.isdir(resolved_workspace):
                raise ValueError("Isolated workspace directory does not exist.")
            os.chdir(resolved_workspace)
            os.environ["NEEMAN_WORKSPACE_DIR"] = resolved_workspace
        elif sandbox_temp_dir is not None:
            if not isinstance(sandbox_temp_dir, str) or not os.path.isabs(sandbox_temp_dir):
                raise ValueError("Sandbox temp directory must be an absolute path.")
            resolved_temp = os.path.realpath(sandbox_temp_dir)
            if not os.path.isdir(resolved_temp):
                raise ValueError("Sandbox temp directory does not exist.")
            os.chdir(resolved_temp)
            for key in ("TEMP", "TMP", "TMPDIR"):
                os.environ[key] = resolved_temp
        if resource_limits and os.name != "nt":
            import resource
            limit_map = {
                "cpu_seconds": resource.RLIMIT_CPU,
                "address_space_bytes": resource.RLIMIT_AS,
                "file_size_bytes": resource.RLIMIT_FSIZE,
                "open_files": resource.RLIMIT_NOFILE,
            }
            for limit_name, requested in resource_limits.items():
                resource_id = limit_map[limit_name]
                _soft, hard = resource.getrlimit(resource_id)
                hard_bound = requested if hard == resource.RLIM_INFINITY else min(requested, hard)
                resource.setrlimit(resource_id, (hard_bound, hard_bound))
        if inspect.iscoroutinefunction(handler):
            result = asyncio.run(handler(arguments))
        else:
            result = handler(arguments)
        if inspect.isawaitable(result):
            result = asyncio.run(result)
        if not isinstance(result, ToolResult):
            raise TypeError("Tool handler must return ToolResult.")
        if result.success and verifier is not None:
            if inspect.iscoroutinefunction(verifier):
                verification = asyncio.run(verifier(arguments, result))
            else:
                verification = verifier(arguments, result)
                if inspect.isawaitable(verification):
                    verification = asyncio.run(verification)
            if verification is True:
                result.verified = True
            else:
                reason = (
                    verification if isinstance(verification, str)
                    else "Postcondition verifier returned false."
                )
                result.success = False
                result.verified = False
                result.verification_error = reason
                result.error = f"Postcondition verification failed: {reason}"
        payload = json.dumps(
            {
                "ok": True,
                "worker_thread_count": threading.active_count(),
                "result": {
                    "success": result.success,
                    "output": result.output,
                    "error": result.error,
                    "verified": result.verified,
                    "verification_error": result.verification_error,
                },
            },
            ensure_ascii=False,
            allow_nan=False,
            separators=(",", ":"),
        ).encode("utf-8")
    except BaseException as exc:
        payload = json.dumps(
            {
                "ok": False,
                "worker_thread_count": threading.active_count(),
                "error": f"{type(exc).__name__}: {exc}",
            },
            ensure_ascii=False,
            separators=(",", ":"),
        ).encode("utf-8")
    try:
        if len(payload) > SANDBOX_MAX_OUTPUT_BYTES:
            payload = b'{"ok":false,"error":"Isolated worker response exceeded 1 MiB."}'
        try:
            send_conn.send_bytes(payload)
        except (BrokenPipeError, EOFError, OSError):
            # The parent may have timed out, cancelled, or closed its receive
            # endpoint while this worker was finishing. A failed response
            # delivery must not emit an unhandled child-process traceback; the
            # parent remains authoritative for timeout/cancellation semantics.
            pass
    finally:
        send_conn.close()




def _terminate_worker_tree(process, grace_seconds: float = 0.15) -> None:
    """Best-effort termination of an isolated worker and its descendants.

    POSIX workers call setsid() before invoking tool code, so their process
    group is isolated from the host application. Windows currently falls
    back to terminating the multiprocessing child; Job Object containment is
    still required for equivalent descendant cleanup there.
    """
    pid = process.pid
    if pid is None:
        return
    if os.name != "nt":
        group_found = True
        try:
            os.killpg(pid, signal.SIGTERM)
        except ProcessLookupError:
            # The deadline may expire before the spawned worker executes
            # setsid(); in that startup window, terminate the child directly.
            group_found = False
            if process.is_alive():
                process.terminate()
        if group_found:
            deadline = time.monotonic() + max(0.0, grace_seconds)
            while time.monotonic() < deadline:
                try:
                    os.killpg(pid, 0)
                except ProcessLookupError:
                    break
                time.sleep(0.02)
            else:
                try:
                    os.killpg(pid, signal.SIGKILL)
                except ProcessLookupError:
                    pass
        process.join(max(0.1, grace_seconds))
        if process.is_alive():
            process.kill()
            process.join(1.0)
        return
    if process.is_alive():
        process.terminate()
        process.join(1.0)
        if process.is_alive() and hasattr(process, "kill"):
            process.kill()
            # kill() only sends the termination request; it does not reap the
            # multiprocessing child. Join again before callers close its handle.
            process.join(1.0)


@dataclass
class ExecutionRecord:
    """单次工具执行的审计记录。"""

    execution_id: str
    tool_name: str
    started_at: datetime
    finished_at: datetime
    duration_seconds: float
    status: str
    error: str | None = None
    task_id: str | None = None
    tool_call_id: str | None = None

    def to_dict(self) -> dict:
        return {
            "execution_id": self.execution_id,
            "tool_name": self.tool_name,
            "started_at": self.started_at.isoformat(),
            "finished_at": self.finished_at.isoformat(),
            "duration_seconds": self.duration_seconds,
            "status": self.status,
            "error": self.error,
            "task_id": self.task_id,
            "tool_call_id": self.tool_call_id,
        }


class ToolExecutor:
    """Neeman 统一工具执行引擎。"""

    def __init__(
        self,
        registry: ToolRegistry,
        default_timeout: float = 30.0,
        audit_storage: AuditStorage | None = None,
        redactor: SecretRedactor | None = None,
    ):
        if (
            isinstance(default_timeout, bool)
            or not isinstance(default_timeout, (int, float))
            or not math.isfinite(default_timeout)
            or default_timeout <= 0
        ):
            raise ValueError(
                "default_timeout must be a positive finite number."
            )

        self.registry = registry
        self.default_timeout = float(default_timeout)

        # 内存审计记录。
        self.audit_log: list[ExecutionRecord] = []

        # SQLite 审计存储。
        self.audit_storage = audit_storage
        if redactor is not None and not isinstance(redactor, SecretRedactor):
            raise TypeError("redactor must be a SecretRedactor instance.")
        self.redactor = redactor or SecretRedactor()

        # 最近一次 SQLite 写入错误。
        self.last_audit_storage_error: str | None = None
        self.sandbox = SandboxManager()

    def sandbox_capabilities(self) -> dict[str, Any]:
        """Return the active platform's sandbox boundary capabilities."""
        return self.sandbox.capabilities().to_dict()

    async def execute(
        self,
        name: str,
        arguments: dict[str, Any] | None = None,
        timeout: float | None = None,
        task_id: str | None = None,
        tool_call_id: str | None = None,
        workspace_dir: str | None = None,
    ) -> ToolResult:
        """执行工具，并自动生成审计记录。

        Non-isolated synchronous handlers and verifiers run in worker threads;
        timeout stops waiting but cannot terminate those threads. Tools marked
        `requires_process_isolation` run both handler and verifier in a spawned,
        killable process with bounded IPC, a scrubbed environment and a private
        temporary directory. Process isolation is not an OS sandbox: the child
        retains the NE'EMAN user's filesystem/network permissions. Tools marked
        `requires_os_sandbox` use Linux Bubblewrap or Windows AppContainer when
        available and fail closed when the platform OS-sandbox backend is
        unavailable.
        """
        if task_id is not None and (
            not isinstance(task_id, str) or not task_id.strip()
        ):
            raise ValueError("task_id must be a non-empty string or None.")
        if tool_call_id is not None and (
            not isinstance(tool_call_id, str) or not tool_call_id.strip()
        ):
            raise ValueError(
                "tool_call_id must be a non-empty string or None."
            )

        started_at = datetime.now(timezone.utc)
        monotonic_start = time.perf_counter()

        execution_id = str(uuid4())
        status = "failed"
        error_message = None

        try:
            tool = self.registry.require(name)

            if getattr(tool, "declared_permission", None) == "deny":
                raise PermissionError(
                    "Tool declares permission=deny; execution blocked."
                )

            if arguments is None:
                arguments = {}

            if not isinstance(arguments, dict):
                raise ValueError(
                    "Tool arguments must be a dictionary."
                )

            self._validate_arguments(
                tool.parameters,
                arguments,
            )

            if getattr(tool, "requires_workspace", False) and workspace_dir is None:
                raise PermissionError(
                    "Tool requires a workspace; execution blocked."
                )

            # OS-sandbox tools never downgrade to an ordinary spawned process.
            # Linux uses Bubblewrap; unsupported platforms fail closed.
            if tool.requires_os_sandbox:
                self.sandbox.require_os_sandbox()

            effective_timeout = (
                self.default_timeout
                if timeout is None
                else timeout
            )
            if timeout is None and tool.timeout_seconds is not None:
                effective_timeout = tool.timeout_seconds

            if (
                isinstance(effective_timeout, bool)
                or not isinstance(effective_timeout, (int, float))
                or not math.isfinite(effective_timeout)
                or effective_timeout <= 0
            ):
                raise ValueError(
                    "timeout must be a positive finite number."
                )

            if workspace_dir is not None:
                if not isinstance(workspace_dir, str) or not os.path.isabs(workspace_dir):
                    raise ValueError("workspace_dir must be an absolute path or None.")
                if not tool.requires_process_isolation:
                    raise PermissionError(
                        "Workspace-scoped tool execution requires process isolation; execution blocked."
                    )
            if tool.requires_os_sandbox:
                if sys.platform.startswith("linux"):
                    result = await self._execute_bubblewrap(
                        tool.handler, arguments, float(effective_timeout),
                        tool.postcondition_verifier, tool.resource_limits, workspace_dir,
                    )
                elif sys.platform.startswith("win"):
                    result = await self._execute_windows_appcontainer(
                        tool.handler, arguments, float(effective_timeout),
                        tool.postcondition_verifier, tool.resource_limits, workspace_dir,
                    )
                else:
                    raise PermissionError(
                        "Tool requires an OS sandbox, but no supported OS sandbox "
                        "backend is available on this platform; execution blocked."
                    )
            elif tool.requires_process_isolation:
                result = await self._execute_isolated(
                    tool.handler,
                    arguments,
                    float(effective_timeout),
                    tool.postcondition_verifier,
                    tool.resource_limits,
                    workspace_dir,
                )
            else:
                if inspect.iscoroutinefunction(tool.handler):
                    execution = tool.handler(arguments)
                else:
                    execution = asyncio.to_thread(tool.handler, arguments)
                result = await asyncio.wait_for(
                    execution, timeout=float(effective_timeout)
                )

            if not isinstance(result, ToolResult):
                raise TypeError(
                    "Tool handler must return ToolResult."
                )

            if (
                tool.requires_process_isolation
                and tool.postcondition_verifier is not None
                and result.verified is False
            ):
                status = "verification_failed"
                safe_output = self.redactor.redact(result.output)
                error_message = self.redactor.redact_text(
                    result.verification_error or result.error or "Postcondition verification failed."
                )
                return ToolResult(
                    success=False,
                    output=safe_output,
                    error=f"Postcondition verification failed: {error_message}",
                    verified=False,
                    verification_error=error_message,
                )

            if result.success:
                safe_output = self.redactor.redact(result.output)
                if tool.postcondition_verifier is None:
                    status = "succeeded"
                    return ToolResult(
                        success=True,
                        output=safe_output,
                        verified=None,
                    )
                if tool.requires_process_isolation:
                    if result.verified is True:
                        status = "succeeded"
                        return ToolResult(
                            success=True, output=safe_output, verified=True
                        )
                    status = "verification_failed"
                    error_message = self.redactor.redact_text(
                        result.verification_error or "Postcondition verification failed."
                    )
                    return ToolResult(
                        success=False,
                        output=safe_output,
                        error=f"Postcondition verification failed: {error_message}",
                        verified=False,
                        verification_error=error_message,
                    )
                if inspect.iscoroutinefunction(tool.postcondition_verifier):
                    verification = await asyncio.wait_for(
                        tool.postcondition_verifier(arguments, result),
                        timeout=float(effective_timeout),
                    )
                else:
                    verification = await asyncio.wait_for(
                        asyncio.to_thread(
                            tool.postcondition_verifier, arguments, result
                        ),
                        timeout=float(effective_timeout),
                    )
                    if inspect.isawaitable(verification):
                        verification = await asyncio.wait_for(
                            verification, timeout=float(effective_timeout)
                        )
                if verification is True:
                    status = "succeeded"
                    return ToolResult(
                        success=True, output=safe_output, verified=True
                    )
                reason = (
                    verification if isinstance(verification, str)
                    else "Postcondition verifier returned false."
                )
                status = "verification_failed"
                error_message = self.redactor.redact_text(reason)
                return ToolResult(
                    success=False,
                    output=safe_output,
                    error=f"Postcondition verification failed: {error_message}",
                    verified=False,
                    verification_error=error_message,
                )
            status = "failed"
            error_message = self.redactor.redact_text(
                result.error or "Tool execution failed."
            )
            return ToolResult(success=False, error=error_message)

        except asyncio.TimeoutError:
            status = "timed_out"
            error_message = self.redactor.redact_text(
                f"Tool execution timed out: {name}"
            )

            return ToolResult(
                success=False,
                error=error_message,
            )

        except asyncio.CancelledError:
            status = "cancelled"
            error_message = "Tool execution was cancelled."
            raise

        except Exception as exc:
            status = "failed"
            error_message = self.redactor.redact_text(
                f"{type(exc).__name__}: {exc}"
            )

            return ToolResult(
                success=False,
                error=error_message,
            )

        finally:
            finished_at = datetime.now(timezone.utc)
            duration = time.perf_counter() - monotonic_start

            record = ExecutionRecord(
                execution_id=execution_id,
                tool_name=name,
                started_at=started_at,
                finished_at=finished_at,
                duration_seconds=duration,
                status=status,
                error=error_message,
                task_id=task_id,
                tool_call_id=tool_call_id,
            )

            # 第一层：写入内存审计日志。
            self.audit_log.append(record)

            # 第二层：写入 SQLite。
            self.last_audit_storage_error = None

            if self.audit_storage is not None:
                try:
                    self.audit_storage.save(
                        AuditRecord(
                            execution_id=record.execution_id,
                            tool_name=record.tool_name,
                            started_at=record.started_at,
                            finished_at=record.finished_at,
                            duration_seconds=record.duration_seconds,
                            status=record.status,
                            error=record.error,
                            task_id=record.task_id,
                            tool_call_id=record.tool_call_id,
                        )
                    )

                except Exception as exc:
                    self.last_audit_storage_error = self.redactor.redact_text(
                        f"{type(exc).__name__}: {exc}"
                    )
                    logging.getLogger(__name__).error(
                        "Audit persistence failed: %s",
                        self.last_audit_storage_error,
                    )

    async def _execute_bubblewrap(
        self, handler, arguments, timeout: float, verifier=None,
        resource_limits=None, workspace_dir=None,
    ) -> ToolResult:
        """Run a tool with Bubblewrap mount, PID and network isolation."""
        if not sys.platform.startswith("linux"):
            raise PermissionError("Bubblewrap OS sandbox requires Linux; execution blocked.")
        bwrap = shutil.which("bwrap")
        if not bwrap:
            raise PermissionError("Tool requires an OS sandbox, but Bubblewrap (bwrap) is unavailable; execution blocked.")
        if not isinstance(workspace_dir, str) or not os.path.isabs(workspace_dir):
            raise PermissionError("Tool requires an OS sandbox and an absolute workspace; execution blocked.")
        workspace = os.path.realpath(workspace_dir)
        if (
            workspace != os.path.abspath(workspace_dir)
            or not os.path.isdir(workspace)
            or workspace == os.path.sep
        ):
            raise PermissionError("Tool requires an OS sandbox, but its workspace is missing or unsafe; execution blocked.")
        workspace_stat = os.stat(workspace, follow_symlinks=False)
        if (
            workspace_stat.st_uid != os.geteuid()
            or workspace_stat.st_mode & 0o077
            or workspace_stat.st_mode & 0o700 != 0o700
        ):
            raise PermissionError(
                "Tool requires an OS sandbox workspace owned by the current user with private 0700 permissions; execution blocked."
            )
        limits = dict(resource_limits or {})
        supported_limits = {"cpu_seconds", "address_space_bytes", "file_size_bytes", "open_files"}
        unsupported_limits = set(limits) - supported_limits
        if unsupported_limits:
            raise ValueError(
                "Unsupported Linux Bubblewrap resource limits: "
                + ", ".join(sorted(unsupported_limits))
            )
        for name, value in limits.items():
            if isinstance(value, bool) or not isinstance(value, int) or value <= 0:
                raise ValueError(f"Resource limit {name} must be a positive integer.")
        if isinstance(timeout, bool) or not isinstance(timeout, (int, float)) or not math.isfinite(timeout) or timeout <= 0:
            raise ValueError("Bubblewrap timeout must be a positive finite number.")
        try:
            payload = pickle.dumps(
                (handler, arguments, verifier, limits),
                protocol=pickle.HIGHEST_PROTOCOL,
            )
        except Exception as exc:
            raise PermissionError("Sandboxed handler/verifier/arguments are not serializable; execution blocked.") from exc

        package_root = "/opt/neeman-package"
        package_source = os.path.realpath(os.path.dirname(os.path.dirname(__file__)))
        interpreter = os.path.realpath(sys.executable)
        bootstrap = r'''import asyncio, contextlib, inspect, json, pickle, sys, threading
sys.path.insert(0, __PACKAGE_ROOT__)
request = pickle.loads(sys.stdin.buffer.read())
handler, arguments, verifier, limits = request
try:
    if limits:
        import resource
        mapping = {"cpu_seconds": resource.RLIMIT_CPU, "address_space_bytes": resource.RLIMIT_AS,
                   "file_size_bytes": resource.RLIMIT_FSIZE, "open_files": resource.RLIMIT_NOFILE}
        if set(limits) - set(mapping): raise ValueError("Unsupported resource limit in Linux sandbox")
        for name, requested in limits.items():
            rid = mapping[name]
            _soft, hard = resource.getrlimit(rid)
            bound = requested if hard == resource.RLIM_INFINITY else min(requested, hard)
            resource.setrlimit(rid, (bound, bound))
    from neeman.tools.base import ToolResult
    with contextlib.redirect_stdout(sys.stderr):
        result = handler(arguments)
        if inspect.isawaitable(result): result = asyncio.run(result)
    if not isinstance(result, ToolResult): raise TypeError("Tool handler must return ToolResult.")
    if result.success and verifier is not None:
        with contextlib.redirect_stdout(sys.stderr):
            verification = verifier(arguments, result)
            if inspect.isawaitable(verification): verification = asyncio.run(verification)
        if verification is True: result.verified = True
        else:
            reason = verification if isinstance(verification, str) else "Postcondition verifier returned false."
            result.success = False; result.verified = False
            result.verification_error = reason; result.error = "Postcondition verification failed: " + reason
    envelope = {"ok": True, "worker_thread_count": threading.active_count(), "result": {
        "success": result.success, "output": result.output, "error": result.error,
        "verified": result.verified, "verification_error": result.verification_error}}
except BaseException as exc:
    envelope = {"ok": False, "worker_thread_count": threading.active_count(),
                "error": type(exc).__name__ + ": " + str(exc)}
sys.stdout.write(json.dumps(envelope, ensure_ascii=False, allow_nan=False, separators=(",", ":")))
'''.replace("__PACKAGE_ROOT__", repr(package_root))
        command = [
            bwrap, "--die-with-parent", "--new-session", "--unshare-all",
            "--cap-drop", "ALL",
            "--size", str(_BWRAP_ROOT_TMPFS_BYTES), "--tmpfs", "/",
            *_bubblewrap_readonly_mounts(workspace),
            "--dir", "/var",
            "--size", str(_BWRAP_TMPDIR_TMPFS_BYTES), "--tmpfs", "/var/tmp",
            *[part for parent in reversed(list(_absolute_parent_directories(workspace))) for part in ("--dir", parent)],
            "--bind", f"/proc/self/fd/WORKSPACE_FD", workspace,
            "--dir", "/opt", "--dir", package_root,
            "--ro-bind", package_source, os.path.join(package_root, "neeman"),
            "--proc", "/proc", "--dev", "/dev",
            "--clearenv", "--setenv", "HOME", "/nonexistent",
            "--setenv", "TMPDIR", "/var/tmp", "--setenv", "PATH", os.path.dirname(interpreter),
            "--chdir", workspace, interpreter, "-c", bootstrap,
        ]
        try:
            workspace_fd = _open_directory_nofollow(workspace)
        except OSError as exc:
            raise PermissionError(
                "Sandbox workspace changed or contains a symlink during secure open; execution blocked."
            ) from exc
        opened_workspace_stat = os.fstat(workspace_fd)
        if (
            opened_workspace_stat.st_dev != workspace_stat.st_dev
            or opened_workspace_stat.st_ino != workspace_stat.st_ino
            or opened_workspace_stat.st_uid != os.geteuid()
            or opened_workspace_stat.st_mode & 0o077
            or opened_workspace_stat.st_mode & 0o700 != 0o700
        ):
            os.close(workspace_fd)
            raise PermissionError(
                "Sandbox workspace changed during validation; execution blocked."
            )
        command[command.index("/proc/self/fd/WORKSPACE_FD")] = f"/proc/self/fd/{workspace_fd}"
        try:
            process = subprocess.Popen(
                command, stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                stderr=subprocess.DEVNULL, start_new_session=True, close_fds=True,
                pass_fds=(workspace_fd,),
            )
        finally:
            # Popen has synchronously inherited the descriptor (or failed).
            os.close(workspace_fd)

        def write_request():
            try:
                process.stdin.write(payload)
                process.stdin.close()
            except (BrokenPipeError, OSError):
                pass

        def read_bounded_response():
            chunks = []
            total = 0
            while total <= SANDBOX_MAX_OUTPUT_BYTES:
                chunk = process.stdout.read(
                    min(
                        65_536,
                        SANDBOX_MAX_OUTPUT_BYTES + 1 - total,
                    )
                )
                if not chunk:
                    break
                chunks.append(chunk)
                total += len(chunk)
            if total > SANDBOX_MAX_OUTPUT_BYTES:
                raise RuntimeError("Bubblewrap worker response exceeded the 1 MiB limit.")
            return b"".join(chunks)

        try:
            writer = asyncio.create_task(asyncio.to_thread(write_request))
            reader = asyncio.create_task(asyncio.to_thread(read_bounded_response))
            waiter = asyncio.create_task(asyncio.to_thread(process.wait))
            _, response, _ = await asyncio.wait_for(
                asyncio.gather(writer, reader, waiter), timeout=timeout
            )
        except (asyncio.TimeoutError, asyncio.CancelledError, RuntimeError) as exc:
            try:
                os.killpg(process.pid, signal.SIGKILL)
            except ProcessLookupError:
                pass
            await asyncio.to_thread(process.wait)
            if isinstance(exc, asyncio.CancelledError):
                raise
            if isinstance(exc, RuntimeError):
                raise
            raise asyncio.TimeoutError
        finally:
            if process.stdin and not process.stdin.closed:
                process.stdin.close()
            if process.stdout:
                process.stdout.close()
        if process.returncode != 0:
            raise RuntimeError(f"Bubblewrap sandbox exited with status {process.returncode}; execution failed closed.")
        return _decode_isolated_worker_response(response)

    async def _execute_windows_appcontainer(
        self,
        handler,
        arguments,
        timeout: float,
        verifier=None,
        resource_limits=None,
        workspace_dir=None,
    ) -> ToolResult:
        """Run a tool inside a native Windows AppContainer with a Job Object."""
        if os.name != "nt":
            raise PermissionError(
                "Windows AppContainer OS sandbox requires Windows; execution blocked."
            )
        if not isinstance(workspace_dir, str) or not os.path.isabs(workspace_dir):
            raise PermissionError(
                "Tool requires an OS sandbox and an absolute workspace; execution blocked."
            )
        if isinstance(timeout, bool) or not isinstance(timeout, (int, float)) or not math.isfinite(timeout) or timeout <= 0:
            raise ValueError("AppContainer timeout must be a positive finite number.")
        limits = dict(resource_limits or {})
        unsupported = set(limits) - {"job_cpu_seconds", "job_memory_bytes"}
        if unsupported:
            raise ValueError(
                "Unsupported Windows AppContainer resource limits: "
                + ", ".join(sorted(unsupported))
            )
        for name, value in limits.items():
            if isinstance(value, bool) or not isinstance(value, int) or value <= 0:
                raise ValueError(f"Resource limit {name} must be a positive integer.")
        try:
            payload = pickle.dumps(
                (handler, arguments, verifier, {}),
                protocol=pickle.HIGHEST_PROTOCOL,
            )
        except Exception as exc:
            raise PermissionError(
                "Sandboxed handler/verifier/arguments are not serializable; execution blocked."
            ) from exc

        from neeman.tools.windows_sandbox import (
            WindowsAppContainerSession,
            windows_appcontainer_support,
        )

        support = windows_appcontainer_support()
        if not support.supported:
            raise PermissionError(
                "Tool requires an OS sandbox, but Windows AppContainer is "
                f"unavailable ({support.reason}); execution blocked."
            )
        package_source = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
        job = _WindowsJob(limits)
        session = None
        try:
            session = await asyncio.to_thread(
                WindowsAppContainerSession,
                workspace_dir,
                package_source,
                job,
            )
            loop = asyncio.get_running_loop()
            in_flight = loop.run_in_executor(
                None,
                session.communicate,
                payload,
                timeout,
            )
            try:
                response = await asyncio.shield(in_flight)
            except asyncio.CancelledError:
                session.terminate()
                try:
                    await asyncio.shield(in_flight)
                except Exception:
                    pass
                raise
            return _decode_isolated_worker_response(response)
        finally:
            cleanup_errors = []
            if session is not None:
                try:
                    await asyncio.shield(asyncio.to_thread(session.cleanup))
                finally:
                    await asyncio.to_thread(job.close)
                cleanup_errors = list(session.cleanup_errors)
            else:
                await asyncio.to_thread(job.close)
            if cleanup_errors and sys.exc_info()[0] is None:
                raise RuntimeError(
                    "Windows sandbox cleanup failed: " + "; ".join(cleanup_errors)
                )

    async def _execute_isolated(
        self, handler, arguments, timeout: float, verifier=None, resource_limits=None, workspace_dir=None
    ) -> ToolResult:
        """Run a picklable top-level handler in a killable spawned process.

        Spawn is used on every platform to avoid inheriting parent secrets or
        open descriptors. Non-picklable closures fail closed before execution.
        """
        try:
            pickle.dumps(handler, protocol=pickle.HIGHEST_PROTOCOL)
            pickle.dumps(arguments, protocol=pickle.HIGHEST_PROTOCOL)
            if workspace_dir is not None:
                pickle.dumps(workspace_dir, protocol=pickle.HIGHEST_PROTOCOL)
            if verifier is not None:
                pickle.dumps(verifier, protocol=pickle.HIGHEST_PROTOCOL)
        except Exception as exc:
            raise PermissionError(
                "Isolated tool handler/verifier/arguments are not spawn-serializable; fail closed and block execution."
            ) from exc
        # Establish containment before starting the worker. On Windows the
        # worker is gated until its process handle has been assigned to the job.
        if resource_limits:
            windows_limits = {"job_cpu_seconds", "job_memory_bytes"}
            if os.name == "nt":
                unsupported = set(resource_limits) - windows_limits
                if unsupported:
                    raise ValueError(
                        "Unsupported Windows resource limits: " + ", ".join(sorted(unsupported))
                    )
            else:
                unsupported = set(resource_limits) & windows_limits
                if unsupported:
                    raise ValueError(
                        "Windows Job Object limits cannot be used on POSIX: "
                        + ", ".join(sorted(unsupported))
                    )
        windows_job = _WindowsJob(resource_limits) if os.name == "nt" else None
        context = multiprocessing.get_context("spawn")
        recv_conn, send_conn = context.Pipe(duplex=False)
        # Avoid allocating multiprocessing synchronization primitives on POSIX;
        # the startup gate is required only to make Windows Job assignment race-free.
        start_gate = context.Event() if windows_job is not None else None
        sandbox_temp_dir: str | None = None
        process = None
        try:
            sandbox_temp_dir = create_private_temp_dir()
            sandbox_env = sanitize_environment(
                workspace_dir=workspace_dir,
                temp_dir=sandbox_temp_dir,
            )
            process = context.Process(
                target=_isolated_tool_worker,
                args=(
                    send_conn,
                    handler,
                    arguments,
                    verifier,
                    resource_limits,
                    start_gate,
                    workspace_dir,
                    sandbox_temp_dir,
                    sandbox_env,
                ),
                daemon=True,
                name="neeman-tool-worker",
            )
            process.start()
            send_conn.close()
            if windows_job is not None:
                # The worker is gated and cannot invoke tool code before assignment.
                windows_job.assign(process.pid)
                start_gate.set()
            deadline = time.monotonic() + timeout
            while time.monotonic() < deadline:
                if recv_conn.poll():
                    payload = recv_conn.recv_bytes(SANDBOX_MAX_OUTPUT_BYTES)
                    await asyncio.to_thread(process.join, 1.5)
                    worker_thread_count = 1
                    try:
                        envelope = json.loads(payload.decode("utf-8"))
                        reported_count = envelope.get("worker_thread_count", 1)
                        if (
                            isinstance(reported_count, int)
                            and not isinstance(reported_count, bool)
                            and reported_count >= 1
                        ):
                            worker_thread_count = reported_count
                    except (UnicodeDecodeError, json.JSONDecodeError, AttributeError):
                        # The response decoder below remains authoritative for
                        # malformed payloads; cleanup still runs before decoding.
                        pass
                    # The process group is disposable after a response: tools
                    # must not leave descendants running beyond this boundary.
                    await asyncio.to_thread(_terminate_worker_tree, process)
                    await asyncio.to_thread(process.join, 1.0)
                    if process.is_alive():
                        raise RuntimeError(
                            "Isolated worker could not be reaped after response cleanup."
                        )
                    if worker_thread_count > 1:
                        raise RuntimeError(
                            "Isolated worker returned with background threads still running."
                        )
                    return _decode_isolated_worker_response(payload)
                if not process.is_alive():
                    if recv_conn.poll():
                        continue
                    raise RuntimeError(
                        f"Isolated worker exited without a result (exit code {process.exitcode})."
                    )
                await asyncio.sleep(0.01)
            await asyncio.to_thread(_terminate_worker_tree, process)
            await asyncio.to_thread(process.join, 1.5)
            raise asyncio.TimeoutError
        except asyncio.CancelledError:
            await asyncio.to_thread(_terminate_worker_tree, process)
            await asyncio.to_thread(process.join, 1.5)
            raise
        finally:
            if windows_job is not None:
                # KILL_ON_JOB_CLOSE also terminates descendants on normal return.
                windows_job.close()
            recv_conn.close()
            try:
                send_conn.close()
            except OSError:
                pass
            if process is not None and process.pid is not None:
                await asyncio.to_thread(_terminate_worker_tree, process)
                await asyncio.to_thread(process.join, 1.5)
                process.close()
            await asyncio.to_thread(cleanup_private_temp_dir, sandbox_temp_dir)

    def record_control_event(
        self,
        name: str,
        status: str,
        error: str,
        task_id: str | None = None,
        tool_call_id: str | None = None,
    ) -> bool:
        """记录未进入 handler 的工具调用控制结果; return durable-write status."""
        if not isinstance(name, str) or not name.strip():
            raise ValueError("Tool name cannot be empty.")
        if status not in {"approved", "rejected", "failed"}:
            raise ValueError("Control event status must be approved, rejected, or failed.")
        if task_id is not None and (
            not isinstance(task_id, str) or not task_id.strip()
        ):
            raise ValueError("task_id must be a non-empty string or None.")
        if tool_call_id is not None and (
            not isinstance(tool_call_id, str) or not tool_call_id.strip()
        ):
            raise ValueError(
                "tool_call_id must be a non-empty string or None."
            )

        now = datetime.now(timezone.utc)
        safe_error = self.redactor.redact_text(error)
        record = ExecutionRecord(
            execution_id=str(uuid4()),
            tool_name=name,
            started_at=now,
            finished_at=now,
            duration_seconds=0.0,
            status=status,
            error=safe_error,
            task_id=task_id,
            tool_call_id=tool_call_id,
        )
        self.audit_log.append(record)
        self.last_audit_storage_error = None

        if self.audit_storage is not None:
            try:
                self.audit_storage.save(
                    AuditRecord(
                        execution_id=record.execution_id,
                        tool_name=record.tool_name,
                        started_at=record.started_at,
                        finished_at=record.finished_at,
                        duration_seconds=record.duration_seconds,
                        status=record.status,
                        error=record.error,
                        task_id=record.task_id,
                        tool_call_id=record.tool_call_id,
                    )
                )
            except Exception as exc:
                self.last_audit_storage_error = self.redactor.redact_text(
                    f"{type(exc).__name__}: {exc}"
                )
                logging.getLogger(__name__).error(
                    "Audit persistence failed: %s",
                    self.last_audit_storage_error,
                )
                return False
        return True

    def list_audit_records(self) -> list[ExecutionRecord]:
        """返回所有内存审计记录。"""

        return list(self.audit_log)

    def clear_audit_records(self) -> None:
        """清空内存中的审计记录。"""

        self.audit_log.clear()

    @staticmethod
    def _validate_arguments(
        schema: dict[str, Any],
        arguments: dict[str, Any],
    ) -> None:
        """使用 JSON Schema Draft 2020-12 验证工具参数。"""

        if not isinstance(schema, dict):
            raise ValueError(
                "Invalid tool schema: schema must be an object."
            )

        if schema.get("type") == "object":
            properties = schema.get("properties", {})
            required = schema.get("required", [])

            if not isinstance(properties, dict):
                raise ValueError(
                    "Invalid tool schema: properties must be an object."
                )

            if not isinstance(required, list):
                raise ValueError(
                    "Invalid tool schema: required must be a list."
                )

        try:
            Draft202012Validator.check_schema(schema)

        except SchemaError as exc:
            raise ValueError(
                f"Invalid JSON Schema: {exc.message}"
            ) from exc

        validator = Draft202012Validator(schema)

        errors = sorted(
            validator.iter_errors(arguments),
            key=lambda error: (
                list(map(str, error.absolute_path)),
                error.validator or "",
            ),
        )

        if not errors:
            return

        error = errors[0]

        if error.validator == "required":
            missing = error.message.split("'")[1]

            raise ValueError(
                f"Missing required argument: {missing}"
            )

        if error.validator == "additionalProperties":
            unknown = error.message.split("'")[1]

            raise ValueError(
                f"Unknown argument: {unknown}"
            )

        path = ".".join(
            str(part) for part in error.absolute_path
        )

        location = path if path else "arguments"

        raise ValueError(
            f"Invalid argument at '{location}': {error.message}"
        )

    @staticmethod
    def get_execution_time(
        started_at: datetime,
    ) -> float:
        """计算执行耗时，单位为秒。"""

        finished_at = datetime.now(timezone.utc)

        return (
            finished_at - started_at
        ).total_seconds()
