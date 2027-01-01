"""Native Windows AppContainer OS sandbox backend.

The backend launches a Python worker inside a per-execution AppContainer SID
with no network capabilities.  The sandbox workspace and a private temporary
directory are the only writable paths granted to that SID; a minimal read-only
Python runtime snapshot lives under ProgramData.  A Job Object is assigned
while the process is suspended so descendant processes cannot escape the
execution deadline.

Filesystem sandboxing relies on explicit ACL grants:

* workspace: Full control for the per-execution AppContainer SID;
* private temp/package staging: Full control / read-execute for that SID;
* ancestor directories: traverse-only ACE for a fixed capability SID that is
  also attached to the sandbox token (never read/list/write);
* runtime snapshot: read-execute for ALL APPLICATION PACKAGES.

Every grant tied to a per-execution SID is revoked after execution.  The
traverse-only capability ACEs on ancestor directories are intentionally
reused across executions to avoid repeatedly walking large directory trees;
they do not grant file contents access.
"""

from __future__ import annotations

import ctypes
import hashlib
import json
import os
import re
import shutil
import subprocess
import sys
import threading
import time
import uuid
from dataclasses import dataclass
from typing import Any


ALL_APPLICATION_PACKAGES_SID = "S-1-15-2-1"
RUNTIME_CAPABILITY_NAME = "neeman.sandbox.runtime"

_GRANT_ACCESS = 1
_REVOKE_ACCESS = 4
_FILE_TRAVERSE_EXECUTE = 0x1200A0  # READ_CONTROL | SYNCHRONIZE | READ_ATTR | TRAVERSE
_FILE_READ_EXECUTE = 0x1200A9  # _FILE_TRAVERSE_EXECUTE | FILE_READ_DATA
_FILE_ALL_ACCESS = 0x1F01FF
_OBJECT_INHERIT_ACE = 0x1
_CONTAINER_INHERIT_ACE = 0x2
_INHERITANCE_DIRECTORY = _OBJECT_INHERIT_ACE | _CONTAINER_INHERIT_ACE
_ACCESS_ALLOWED_ACE_TYPE = 0
_ACCESS_ALLOWED_OBJECT_ACE_TYPE = 5
_INHERIT_ONLY_ACE = 0x8

_FILE_ATTRIBUTE_REPARSE_POINT = 0x400
_CREATE_NO_WINDOW = 0x08000000
_CREATE_SUSPENDED = 0x00000004
_CREATE_UNICODE_ENVIRONMENT = 0x00000400
_EXTENDED_STARTUPINFO_PRESENT = 0x00080000
_STARTF_USESTDHANDLES = 0x00000100
_HANDLE_FLAG_INHERIT = 0x00000001
_WAIT_OBJECT_0 = 0x00000000
_WAIT_TIMEOUT = 0x00000102
_PROC_THREAD_ATTRIBUTE_SECURITY_CAPABILITIES = 0x00020009
_PROC_THREAD_ATTRIBUTE_HANDLE_LIST = 0x00020002
_SE_GROUP_ENABLED = 0x00000004
_ERROR_BROKEN_PIPE = 109
_ERROR_NO_DATA = 232
_STILL_ACTIVE = 259

_RUNTIME_PROBE_VERSION = 1
_EXCLUDED_LIB_DIRECTORIES = {
    "site-packages",
    "test",
    "idlelib",
    "turtledemo",
    "ensurepip",
    "venv",
    "pydoc_data",
    "__phello__",
    "tkinter",
    "__pycache__",
}

_SUPPORTED_RESOURCE_LIMITS = {"job_cpu_seconds", "job_memory_bytes"}

_WORKER_BOOTSTRAP = r'''import asyncio, contextlib, inspect, json, pickle, sys, threading
sys.path.insert(0, __PACKAGE_ROOT__)
try:
    request = pickle.loads(sys.stdin.buffer.read())
    handler, arguments, verifier, _limits = request
    from neeman.tools.base import ToolResult
    with contextlib.redirect_stdout(sys.stderr):
        result = handler(arguments)
        if inspect.isawaitable(result):
            result = asyncio.run(result)
    if not isinstance(result, ToolResult):
        raise TypeError("Tool handler must return ToolResult.")
    if result.success and verifier is not None:
        with contextlib.redirect_stdout(sys.stderr):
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
            result.error = "Postcondition verification failed: " + reason
    envelope = {
        "ok": True,
        "worker_thread_count": threading.active_count(),
        "result": {
            "success": result.success,
            "output": result.output,
            "error": result.error,
            "verified": result.verified,
            "verification_error": result.verification_error,
        },
    }
except BaseException as exc:
    envelope = {
        "ok": False,
        "worker_thread_count": threading.active_count(),
        "error": type(exc).__name__ + ": " + str(exc),
    }
sys.stdout.buffer.write(
    json.dumps(
        envelope,
        ensure_ascii=False,
        allow_nan=False,
        separators=(",", ":"),
    ).encode("utf-8")
)
sys.stdout.buffer.flush()
'''


if os.name == "nt":
    from ctypes import wintypes

    class _TrusteeW(ctypes.Structure):
        _fields_ = [
            ("pMultipleTrustee", ctypes.c_void_p),
            ("MultipleTrusteeOperation", ctypes.c_int),
            ("TrusteeForm", ctypes.c_int),
            ("TrusteeType", ctypes.c_int),
            ("ptstrName", ctypes.c_void_p),
        ]

    class _ExplicitAccessW(ctypes.Structure):
        _fields_ = [
            ("grfAccessPermissions", wintypes.DWORD),
            ("grfAccessMode", ctypes.c_int),
            ("grfInheritance", wintypes.DWORD),
            ("Trustee", _TrusteeW),
        ]

    class _AclHeader(ctypes.Structure):
        _fields_ = [
            ("AclRevision", ctypes.c_ubyte),
            ("Sbz1", ctypes.c_ubyte),
            ("AclSize", ctypes.c_ushort),
            ("AceCount", ctypes.c_ushort),
            ("Sbz2", ctypes.c_ushort),
        ]

    class _AceHeader(ctypes.Structure):
        _fields_ = [
            ("AceType", ctypes.c_ubyte),
            ("AceFlags", ctypes.c_ubyte),
            ("AceSize", ctypes.c_ushort),
        ]

    class _SidAndAttributes(ctypes.Structure):
        _fields_ = [
            ("Sid", ctypes.c_void_p),
            ("Attributes", wintypes.DWORD),
        ]

    class _SecurityCapabilities(ctypes.Structure):
        _fields_ = [
            ("AppContainerSid", ctypes.c_void_p),
            ("Capabilities", ctypes.c_void_p),
            ("CapabilityCount", wintypes.DWORD),
            ("Reserved", wintypes.DWORD),
        ]

    class _StartupInfoW(ctypes.Structure):
        _fields_ = [
            ("cb", wintypes.DWORD),
            ("lpReserved", wintypes.LPWSTR),
            ("lpDesktop", wintypes.LPWSTR),
            ("lpTitle", wintypes.LPWSTR),
            ("dwX", wintypes.DWORD),
            ("dwY", wintypes.DWORD),
            ("dwXSize", wintypes.DWORD),
            ("dwYSize", wintypes.DWORD),
            ("dwXCountChars", wintypes.DWORD),
            ("dwYCountChars", wintypes.DWORD),
            ("dwFillAttribute", wintypes.DWORD),
            ("dwFlags", wintypes.DWORD),
            ("wShowWindow", wintypes.WORD),
            ("cbReserved2", wintypes.WORD),
            ("lpReserved2", ctypes.c_void_p),
            ("hStdInput", wintypes.HANDLE),
            ("hStdOutput", wintypes.HANDLE),
            ("hStdError", wintypes.HANDLE),
        ]

    class _StartupInfoExW(ctypes.Structure):
        _fields_ = [
            ("StartupInfo", _StartupInfoW),
            ("lpAttributeList", ctypes.c_void_p),
        ]

    class _ProcessInformation(ctypes.Structure):
        _fields_ = [
            ("hProcess", wintypes.HANDLE),
            ("hThread", wintypes.HANDLE),
            ("dwProcessId", wintypes.DWORD),
            ("dwThreadId", wintypes.DWORD),
        ]

    class _TokenUser(ctypes.Structure):
        _fields_ = [("User", _SidAndAttributes)]


class WindowsSandboxUnavailable(PermissionError):
    """Windows AppContainer sandbox prerequisites are unavailable."""


@dataclass(frozen=True)
class _WinSupport:
    supported: bool
    reason: str | None = None


_SUPPORT_CACHE: _WinSupport | None = None
_RUNTIME_LOCK = threading.Lock()
_CAPABILITY_LOCK = threading.Lock()
_CAPABILITY_SID_STRING: str | None = None


def _invalidate_support_cache_for_tests() -> None:
    global _SUPPORT_CACHE
    _SUPPORT_CACHE = None


def windows_appcontainer_support() -> _WinSupport:
    """Report whether the native Windows AppContainer backend can be loaded."""
    global _SUPPORT_CACHE
    if _SUPPORT_CACHE is not None:
        return _SUPPORT_CACHE
    if os.name != "nt":
        _SUPPORT_CACHE = _WinSupport(
            False,
            "Windows AppContainer is only available on Windows hosts.",
        )
        return _SUPPORT_CACHE
    try:
        kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
        advapi32 = ctypes.WinDLL("advapi32", use_last_error=True)
        userenv = ctypes.WinDLL("userenv", use_last_error=True)
        kernelbase = ctypes.WinDLL("kernelbase", use_last_error=True)
        for name in (
            "CreateProcessW",
            "InitializeProcThreadAttributeList",
            "UpdateProcThreadAttribute",
            "CreatePipe",
            "PeekNamedPipe",
        ):
            getattr(kernel32, name)
        for name in (
            "ConvertStringSidToSidW",
            "GetNamedSecurityInfoW",
            "SetEntriesInAclW",
            "SetNamedSecurityInfoW",
            "GetAce",
            "EqualSid",
        ):
            getattr(advapi32, name)
        for name in ("CreateAppContainerProfile", "DeleteAppContainerProfile"):
            getattr(userenv, name)
        getattr(kernelbase, "DeriveCapabilitySidsFromName")
        version = sys.getwindowsversion()
        if (version.major, version.minor) < (6, 2):
            _SUPPORT_CACHE = _WinSupport(
                False,
                "Windows AppContainer requires Windows 8 or newer.",
            )
        else:
            _SUPPORT_CACHE = _WinSupport(True)
    except Exception as exc:  # pragma: no cover - only on limited Windows hosts
        _SUPPORT_CACHE = _WinSupport(
            False,
            f"Windows AppContainer APIs are unavailable: {type(exc).__name__}: {exc}",
        )
    return _SUPPORT_CACHE


class _Win32SandboxApi:
    """Minimal ctypes bindings for AppContainer, ACL and pipe operations."""

    def __init__(self) -> None:
        if os.name != "nt":
            raise OSError("Windows AppContainer sandbox is only available on Windows.")
        self.kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
        self.advapi32 = ctypes.WinDLL("advapi32", use_last_error=True)
        self.userenv = ctypes.WinDLL("userenv", use_last_error=True)
        self.kernelbase = ctypes.WinDLL("kernelbase", use_last_error=True)

        k32 = self.kernel32
        adv = self.advapi32
        uenv = self.userenv
        kbase = self.kernelbase

        k32.LocalFree.argtypes = [ctypes.c_void_p]
        k32.LocalFree.restype = ctypes.c_void_p
        k32.CloseHandle.argtypes = [wintypes.HANDLE]
        k32.CloseHandle.restype = wintypes.BOOL
        k32.CreatePipe.argtypes = [
            ctypes.POINTER(wintypes.HANDLE),
            ctypes.POINTER(wintypes.HANDLE),
            ctypes.c_void_p,
            wintypes.DWORD,
        ]
        k32.CreatePipe.restype = wintypes.BOOL
        k32.SetHandleInformation.argtypes = [
            wintypes.HANDLE,
            wintypes.DWORD,
            wintypes.DWORD,
        ]
        k32.SetHandleInformation.restype = wintypes.BOOL
        k32.CreateFileW.argtypes = [
            wintypes.LPCWSTR,
            wintypes.DWORD,
            wintypes.DWORD,
            ctypes.c_void_p,
            wintypes.DWORD,
            wintypes.DWORD,
            ctypes.c_void_p,
        ]
        k32.CreateFileW.restype = wintypes.HANDLE
        k32.ReadFile.argtypes = [
            wintypes.HANDLE,
            ctypes.c_void_p,
            wintypes.DWORD,
            ctypes.POINTER(wintypes.DWORD),
            ctypes.c_void_p,
        ]
        k32.ReadFile.restype = wintypes.BOOL
        k32.WriteFile.argtypes = [
            wintypes.HANDLE,
            ctypes.c_void_p,
            wintypes.DWORD,
            ctypes.POINTER(wintypes.DWORD),
            ctypes.c_void_p,
        ]
        k32.WriteFile.restype = wintypes.BOOL
        k32.PeekNamedPipe.argtypes = [
            wintypes.HANDLE,
            ctypes.c_void_p,
            wintypes.DWORD,
            ctypes.c_void_p,
            ctypes.POINTER(wintypes.DWORD),
            ctypes.POINTER(wintypes.DWORD),
        ]
        k32.PeekNamedPipe.restype = wintypes.BOOL
        k32.InitializeProcThreadAttributeList.argtypes = [
            ctypes.c_void_p,
            wintypes.DWORD,
            wintypes.DWORD,
            ctypes.POINTER(ctypes.c_size_t),
        ]
        k32.InitializeProcThreadAttributeList.restype = wintypes.BOOL
        k32.UpdateProcThreadAttribute.argtypes = [
            ctypes.c_void_p,
            wintypes.DWORD,
            ctypes.c_size_t,
            ctypes.c_void_p,
            ctypes.c_size_t,
            ctypes.c_void_p,
            ctypes.c_void_p,
        ]
        k32.UpdateProcThreadAttribute.restype = wintypes.BOOL
        k32.DeleteProcThreadAttributeList.argtypes = [ctypes.c_void_p]
        k32.DeleteProcThreadAttributeList.restype = None
        k32.CreateProcessW.argtypes = [
            wintypes.LPCWSTR,
            wintypes.LPWSTR,
            ctypes.c_void_p,
            ctypes.c_void_p,
            wintypes.BOOL,
            wintypes.DWORD,
            ctypes.c_void_p,
            wintypes.LPCWSTR,
            ctypes.c_void_p,
            ctypes.POINTER(_ProcessInformation),
        ]
        k32.CreateProcessW.restype = wintypes.BOOL
        k32.ResumeThread.argtypes = [wintypes.HANDLE]
        k32.ResumeThread.restype = wintypes.DWORD
        k32.WaitForSingleObject.argtypes = [wintypes.HANDLE, wintypes.DWORD]
        k32.WaitForSingleObject.restype = wintypes.DWORD
        k32.GetExitCodeProcess.argtypes = [
            wintypes.HANDLE,
            ctypes.POINTER(wintypes.DWORD),
        ]
        k32.GetExitCodeProcess.restype = wintypes.BOOL
        k32.TerminateProcess.argtypes = [wintypes.HANDLE, wintypes.UINT]
        k32.TerminateProcess.restype = wintypes.BOOL
        k32.GetCurrentProcess.argtypes = []
        k32.GetCurrentProcess.restype = wintypes.HANDLE

        adv.OpenProcessToken.argtypes = [
            wintypes.HANDLE,
            wintypes.DWORD,
            ctypes.POINTER(wintypes.HANDLE),
        ]
        adv.OpenProcessToken.restype = wintypes.BOOL
        adv.GetTokenInformation.argtypes = [
            wintypes.HANDLE,
            ctypes.c_int,
            ctypes.c_void_p,
            wintypes.DWORD,
            ctypes.POINTER(wintypes.DWORD),
        ]
        adv.GetTokenInformation.restype = wintypes.BOOL

        adv.ConvertStringSidToSidW.argtypes = [
            wintypes.LPCWSTR,
            ctypes.POINTER(ctypes.c_void_p),
        ]
        adv.ConvertStringSidToSidW.restype = wintypes.BOOL
        adv.ConvertSidToStringSidW.argtypes = [
            ctypes.c_void_p,
            ctypes.POINTER(ctypes.c_void_p),
        ]
        adv.ConvertSidToStringSidW.restype = wintypes.BOOL
        adv.FreeSid.argtypes = [ctypes.c_void_p]
        adv.FreeSid.restype = ctypes.c_void_p
        adv.GetNamedSecurityInfoW.argtypes = [
            wintypes.LPCWSTR,
            ctypes.c_int,
            wintypes.DWORD,
            ctypes.c_void_p,
            ctypes.c_void_p,
            ctypes.POINTER(ctypes.c_void_p),
            ctypes.c_void_p,
            ctypes.POINTER(ctypes.c_void_p),
        ]
        adv.GetNamedSecurityInfoW.restype = wintypes.DWORD
        adv.SetEntriesInAclW.argtypes = [
            wintypes.ULONG,
            ctypes.POINTER(_ExplicitAccessW),
            ctypes.c_void_p,
            ctypes.POINTER(ctypes.c_void_p),
        ]
        adv.SetEntriesInAclW.restype = wintypes.DWORD
        adv.SetNamedSecurityInfoW.argtypes = [
            wintypes.LPCWSTR,
            ctypes.c_int,
            wintypes.DWORD,
            ctypes.c_void_p,
            ctypes.c_void_p,
            ctypes.c_void_p,
            ctypes.c_void_p,
        ]
        adv.SetNamedSecurityInfoW.restype = wintypes.DWORD
        adv.GetAce.argtypes = [
            ctypes.c_void_p,
            wintypes.DWORD,
            ctypes.POINTER(ctypes.c_void_p),
        ]
        adv.GetAce.restype = wintypes.BOOL
        adv.EqualSid.argtypes = [ctypes.c_void_p, ctypes.c_void_p]
        adv.EqualSid.restype = wintypes.BOOL

        uenv.CreateAppContainerProfile.argtypes = [
            wintypes.LPCWSTR,
            wintypes.LPCWSTR,
            wintypes.LPCWSTR,
            ctypes.c_void_p,
            wintypes.DWORD,
            ctypes.POINTER(ctypes.c_void_p),
        ]
        uenv.CreateAppContainerProfile.restype = ctypes.c_long
        uenv.DeleteAppContainerProfile.argtypes = [wintypes.LPCWSTR]
        uenv.DeleteAppContainerProfile.restype = ctypes.c_long

        kbase.DeriveCapabilitySidsFromName.argtypes = [
            wintypes.LPCWSTR,
            ctypes.POINTER(ctypes.POINTER(ctypes.c_void_p)),
            ctypes.POINTER(wintypes.DWORD),
            ctypes.POINTER(ctypes.POINTER(ctypes.c_void_p)),
            ctypes.POINTER(wintypes.DWORD),
        ]
        kbase.DeriveCapabilitySidsFromName.restype = wintypes.BOOL

    @staticmethod
    def _raise(what: str) -> None:
        error = ctypes.get_last_error()
        raise OSError(f"{what} failed with Windows error {error}: {ctypes.FormatError(error)}")

    def close_handle(self, handle: Any) -> None:
        if handle not in (None, 0):
            self.kernel32.CloseHandle(handle)

    def sid_from_string(self, sid: str) -> Any:
        pointer = ctypes.c_void_p()
        if not self.advapi32.ConvertStringSidToSidW(sid, ctypes.byref(pointer)):
            self._raise("ConvertStringSidToSidW")
        return pointer

    def sid_to_string(self, sid: Any) -> str:
        pointer = ctypes.c_void_p()
        if not self.advapi32.ConvertSidToStringSidW(sid, ctypes.byref(pointer)):
            self._raise("ConvertSidToStringSidW")
        try:
            return ctypes.wstring_at(pointer.value)
        finally:
            self.kernel32.LocalFree(pointer)

    def free_sid(self, sid: Any) -> None:
        if sid:
            self.advapi32.FreeSid(sid)

    def current_user_sid_string(self) -> str:
        token = wintypes.HANDLE()
        if not self.advapi32.OpenProcessToken(
            self.kernel32.GetCurrentProcess(),
            0x0008,  # TOKEN_QUERY
            ctypes.byref(token),
        ):
            self._raise("OpenProcessToken")
        try:
            needed = wintypes.DWORD(0)
            self.advapi32.GetTokenInformation(
                token,
                1,  # TokenUser
                None,
                0,
                ctypes.byref(needed),
            )
            if needed.value == 0:
                self._raise("GetTokenInformation(TokenUser size)")
            buffer = ctypes.create_string_buffer(needed.value)
            if not self.advapi32.GetTokenInformation(
                token,
                1,
                buffer,
                needed.value,
                ctypes.byref(needed),
            ):
                self._raise("GetTokenInformation(TokenUser)")
            token_user = ctypes.cast(buffer, ctypes.POINTER(_TokenUser)).contents
            return self.sid_to_string(ctypes.c_void_p(token_user.User.Sid))
        finally:
            self.close_handle(token)

    def protect_sandbox_root(self, path: str) -> None:
        """Set a protected DACL on internal sandbox storage.

        Only SYSTEM, Administrators and the current user receive full control;
        AppContainers receive traverse-only access so they can reach their
        isolated run subdirectories without listing or reading siblings.
        """
        user_sid_string = self.current_user_sid_string()
        sids = {
            "SYSTEM": self.sid_from_string("S-1-5-18"),
            "ADMINISTRATORS": self.sid_from_string("S-1-5-32-544"),
            "USER": self.sid_from_string(user_sid_string),
            "ALL_APPLICATION_PACKAGES": self.sid_from_string(
                ALL_APPLICATION_PACKAGES_SID
            ),
        }
        entries = (_ExplicitAccessW * 4)()
        specifications = [
            ("SYSTEM", _FILE_ALL_ACCESS),
            ("ADMINISTRATORS", _FILE_ALL_ACCESS),
            ("USER", _FILE_ALL_ACCESS),
            ("ALL_APPLICATION_PACKAGES", _FILE_TRAVERSE_EXECUTE),
        ]
        for index, (name, mask) in enumerate(specifications):
            entry = entries[index]
            entry.grfAccessPermissions = mask
            entry.grfAccessMode = _GRANT_ACCESS
            entry.grfInheritance = _INHERITANCE_DIRECTORY
            entry.Trustee.pMultipleTrustee = None
            entry.Trustee.MultipleTrusteeOperation = 0
            entry.Trustee.TrusteeForm = 0
            entry.Trustee.TrusteeType = 0
            entry.Trustee.ptstrName = sids[name].value
        new_dacl = ctypes.c_void_p()
        try:
            error = self.advapi32.SetEntriesInAclW(
                4,
                entries,
                None,
                ctypes.byref(new_dacl),
            )
            if error:
                raise OSError(
                    f"SetEntriesInAclW failed for {path} with Windows error {error}: "
                    f"{ctypes.FormatError(error)}"
                )
            error = self.advapi32.SetNamedSecurityInfoW(
                path,
                1,
                0x00000004 | 0x80000000,  # DACL | PROTECTED_DACL
                None,
                None,
                new_dacl,
                None,
            )
            if error:
                raise OSError(
                    f"SetNamedSecurityInfoW failed for {path} with Windows error {error}: "
                    f"{ctypes.FormatError(error)}"
                )
        finally:
            if new_dacl.value:
                self.kernel32.LocalFree(new_dacl)
            for sid in sids.values():
                self.free_sid(sid)

    def set_acl_entry(
        self,
        path: str,
        sid: Any,
        mode: int,
        access_mask: int,
        inheritance: int,
    ) -> None:
        descriptor = ctypes.c_void_p()
        dacl = ctypes.c_void_p()
        error = self.advapi32.GetNamedSecurityInfoW(
            path,
            1,  # SE_FILE_OBJECT
            0x00000004,  # DACL_SECURITY_INFORMATION
            None,
            None,
            ctypes.byref(dacl),
            None,
            ctypes.byref(descriptor),
        )
        if error:
            raise OSError(
                f"GetNamedSecurityInfoW failed for {path} with Windows error {error}: "
                f"{ctypes.FormatError(error)}"
            )
        new_dacl = ctypes.c_void_p()
        try:
            entry = _ExplicitAccessW()
            entry.grfAccessPermissions = access_mask
            entry.grfAccessMode = mode
            entry.grfInheritance = inheritance
            entry.Trustee.pMultipleTrustee = None
            entry.Trustee.MultipleTrusteeOperation = 0
            entry.Trustee.TrusteeForm = 0  # TRUSTEE_IS_SID
            entry.Trustee.TrusteeType = 0  # TRUSTEE_IS_UNKNOWN
            entry.Trustee.ptstrName = sid.value
            error = self.advapi32.SetEntriesInAclW(
                1,
                ctypes.byref(entry),
                dacl,
                ctypes.byref(new_dacl),
            )
            if error:
                raise OSError(
                    f"SetEntriesInAclW failed for {path} with Windows error {error}: "
                    f"{ctypes.FormatError(error)}"
                )
            error = self.advapi32.SetNamedSecurityInfoW(
                path,
                1,
                0x00000004,
                None,
                None,
                new_dacl,
                None,
            )
            if error:
                raise OSError(
                    f"SetNamedSecurityInfoW failed for {path} with Windows error {error}: "
                    f"{ctypes.FormatError(error)}"
                )
        finally:
            if new_dacl.value:
                self.kernel32.LocalFree(new_dacl)
            if descriptor.value:
                self.kernel32.LocalFree(descriptor)

    def has_allowed_ace(
        self,
        path: str,
        sid: Any,
        *,
        required_mask: int = 0x20,
        require_directory_inherit: bool = False,
    ) -> bool:
        descriptor = ctypes.c_void_p()
        dacl = ctypes.c_void_p()
        error = self.advapi32.GetNamedSecurityInfoW(
            path,
            1,
            0x00000004,
            None,
            None,
            ctypes.byref(dacl),
            None,
            ctypes.byref(descriptor),
        )
        if error:
            raise OSError(
                f"GetNamedSecurityInfoW failed for {path} with Windows error {error}: "
                f"{ctypes.FormatError(error)}"
            )
        try:
            if not dacl.value:
                return False
            acl = ctypes.cast(dacl, ctypes.POINTER(_AclHeader)).contents
            for index in range(acl.AceCount):
                pointer = ctypes.c_void_p()
                if not self.advapi32.GetAce(dacl, index, ctypes.byref(pointer)):
                    self._raise("GetAce")
                header = ctypes.cast(pointer, ctypes.POINTER(_AceHeader)).contents
                if header.AceType not in (
                    _ACCESS_ALLOWED_ACE_TYPE,
                    _ACCESS_ALLOWED_OBJECT_ACE_TYPE,
                ):
                    continue
                if header.AceFlags & _INHERIT_ONLY_ACE:
                    continue
                mask = wintypes.DWORD.from_address(pointer.value + 4).value
                if header.AceType == _ACCESS_ALLOWED_ACE_TYPE:
                    sid_address = pointer.value + 8
                else:
                    object_flags = wintypes.DWORD.from_address(pointer.value + 8).value
                    offset = 12
                    if object_flags & 0x1:
                        offset += 16
                    if object_flags & 0x2:
                        offset += 16
                    sid_address = pointer.value + offset
                if not self.advapi32.EqualSid(ctypes.c_void_p(sid_address), sid):
                    continue
                if (mask & required_mask) != required_mask:
                    continue
                if require_directory_inherit:
                    required_flags = _INHERITANCE_DIRECTORY
                    if (header.AceFlags & required_flags) != required_flags:
                        continue
                return True
            return False
        finally:
            if descriptor.value:
                self.kernel32.LocalFree(descriptor)


_API: _Win32SandboxApi | None = None


def _api() -> _Win32SandboxApi:
    global _API
    if _API is None:
        _API = _Win32SandboxApi()
    return _API


def _capability_sid_string(api: _Win32SandboxApi) -> str:
    global _CAPABILITY_SID_STRING
    with _CAPABILITY_LOCK:
        if _CAPABILITY_SID_STRING is not None:
            return _CAPABILITY_SID_STRING
        group_sids = ctypes.POINTER(ctypes.c_void_p)()
        group_count = wintypes.DWORD(0)
        capability_sids = ctypes.POINTER(ctypes.c_void_p)()
        capability_count = wintypes.DWORD(0)
        ok = api.kernelbase.DeriveCapabilitySidsFromName(
            RUNTIME_CAPABILITY_NAME,
            ctypes.byref(group_sids),
            ctypes.byref(group_count),
            ctypes.byref(capability_sids),
            ctypes.byref(capability_count),
        )
        if not ok or capability_count.value < 1 or not capability_sids:
            raise WindowsSandboxUnavailable(
                "Unable to derive the Windows sandbox capability SID; execution blocked."
            )
        sid_string = api.sid_to_string(capability_sids[0])
        _CAPABILITY_SID_STRING = sid_string
        return sid_string


def _program_data_neeman_root() -> str:
    base = os.environ.get("ProgramData")
    if not base:
        system_drive = os.environ.get("SystemDrive", "C:")
        base = os.path.join(system_drive + os.sep, "ProgramData")
    return os.path.abspath(os.path.join(base, "NEEMAN"))


def _runtime_fingerprint(interpreter: str) -> str:
    payload = "|".join(
        [
            str(_RUNTIME_PROBE_VERSION),
            sys.version,
            os.path.normcase(os.path.abspath(interpreter)),
            os.path.normcase(os.path.abspath(sys.base_prefix)),
        ]
    )
    return hashlib.sha256(payload.encode("utf-8")).hexdigest()[:16]


def _copy_selected_runtime(source_root: str, destination_root: str) -> None:
    excluded = _EXCLUDED_LIB_DIRECTORIES
    for entry in os.listdir(source_root):
        source = os.path.join(source_root, entry)
        target = os.path.join(destination_root, entry)
        if os.path.isfile(source):
            shutil.copy2(source, target)
        elif entry == "DLLs" and os.path.isdir(source):
            shutil.copytree(source, target)
    source_lib = os.path.join(source_root, "Lib")
    target_lib = os.path.join(destination_root, "Lib")
    os.makedirs(target_lib, exist_ok=True)
    for entry in os.listdir(source_lib):
        source = os.path.join(source_lib, entry)
        target = os.path.join(target_lib, entry)
        if os.path.isfile(source):
            shutil.copy2(source, target)
        elif os.path.isdir(source) and entry not in excluded:
            shutil.copytree(source, target)
    marker = os.path.join(destination_root, "sandbox-runtime.json")
    with open(marker, "w", encoding="utf-8") as handle:
        json.dump(
            {
                "probe_version": _RUNTIME_PROBE_VERSION,
                "python_version": sys.version,
                "source_prefix": os.path.abspath(sys.base_prefix),
                "excluded_lib_directories": sorted(excluded),
                "site_packages_included": False,
            },
            handle,
            sort_keys=True,
        )


def ensure_runtime_snapshot(
    api: _Win32SandboxApi,
    *,
    interpreter: str | None = None,
) -> str:
    """Return a read-only Python runtime directory usable by AppContainers."""
    executable = os.path.abspath(interpreter or sys.executable)
    source_root = os.path.abspath(sys.base_prefix)
    executable_name = os.path.basename(executable)
    if not os.path.isfile(executable):
        raise WindowsSandboxUnavailable(
            "Python interpreter is unavailable for the Windows sandbox; execution blocked."
        )
    if not os.path.isdir(os.path.join(source_root, "Lib")):
        raise WindowsSandboxUnavailable(
            "Python standard library is unavailable for the Windows sandbox; execution blocked."
        )
    root = _program_data_neeman_root()
    runtime_parent = os.path.join(root, "sandbox-runtime")
    target = os.path.join(runtime_parent, _runtime_fingerprint(executable))
    target_exe = os.path.join(target, executable_name)
    with _RUNTIME_LOCK:
        try:
            os.makedirs(root, exist_ok=True)
            os.makedirs(runtime_parent, exist_ok=True)
        except OSError as exc:
            raise WindowsSandboxUnavailable(
                f"Windows sandbox runtime directory is not writable: {exc}"
            ) from exc
        all_packages = api.sid_from_string(ALL_APPLICATION_PACKAGES_SID)
        try:
            protection_marker = os.path.join(root, "ACL_PROTECTION_V1")
            if not os.path.isfile(protection_marker):
                api.protect_sandbox_root(root)
                with open(protection_marker, "w", encoding="utf-8") as handle:
                    handle.write("protected\n")
            if not api.has_allowed_ace(
                root,
                all_packages,
                required_mask=0x20,
                require_directory_inherit=True,
            ):
                api.set_acl_entry(
                    root,
                    all_packages,
                    _GRANT_ACCESS,
                    _FILE_TRAVERSE_EXECUTE,
                    _INHERITANCE_DIRECTORY,
                )
            if os.path.isfile(target_exe) and os.path.isfile(
                os.path.join(target, "sandbox-runtime.json")
            ):
                return target
            build_dir = os.path.join(runtime_parent, f".build-{uuid.uuid4().hex}")
            os.makedirs(build_dir)
            try:
                api.set_acl_entry(
                    build_dir,
                    all_packages,
                    _GRANT_ACCESS,
                    _FILE_READ_EXECUTE,
                    _INHERITANCE_DIRECTORY,
                )
                _copy_selected_runtime(source_root, build_dir)
                # The executable filename is preserved from the source root;
                # verify the copied interpreter exists before publishing.
                if not os.path.isfile(os.path.join(build_dir, executable_name)):
                    raise WindowsSandboxUnavailable(
                        "Python interpreter could not be staged for the Windows sandbox."
                    )
                try:
                    os.replace(build_dir, target)
                except OSError:
                    if not (
                        os.path.isfile(target_exe)
                        and os.path.isfile(os.path.join(target, "sandbox-runtime.json"))
                    ):
                        raise
            finally:
                if os.path.isdir(build_dir):
                    shutil.rmtree(build_dir, ignore_errors=True)
            if not os.path.isfile(target_exe):
                raise WindowsSandboxUnavailable(
                    "Windows sandbox runtime snapshot could not be created; execution blocked."
                )
            return target
        finally:
            api.free_sid(all_packages)


def validate_workspace(workspace_dir: Any) -> str:
    """Validate and canonicalize an OS-sandbox workspace on Windows."""
    if not isinstance(workspace_dir, str) or not os.path.isabs(workspace_dir):
        raise PermissionError(
            "Tool requires an OS sandbox and an absolute workspace; execution blocked."
        )
    workspace = os.path.abspath(workspace_dir)
    drive, tail = os.path.splitdrive(workspace)
    if (
        not drive
        or drive.upper().startswith("\\\\")
        or not re.fullmatch(r"[A-Za-z]:", drive)
    ):
        raise PermissionError(
            "Tool requires an OS sandbox, but its workspace must be a local drive path; execution blocked."
        )
    normalized_tail = tail.strip("\\/")
    if not normalized_tail:
        raise PermissionError(
            "Tool requires an OS sandbox, but its workspace is a drive root; execution blocked."
        )
    if not os.path.exists(workspace) or not os.path.isdir(workspace):
        raise PermissionError(
            "Tool requires an OS sandbox, but its workspace is missing or unsafe; execution blocked."
        )
    try:
        resolved = os.path.realpath(workspace)
    except OSError as exc:
        raise PermissionError(
            "Tool requires an OS sandbox, but its workspace could not be resolved; execution blocked."
        ) from exc
    if os.path.normcase(os.path.normpath(resolved)) != os.path.normcase(
        os.path.normpath(workspace)
    ):
        raise PermissionError(
            "Tool requires an OS sandbox, but its workspace contains a symlink or junction; execution blocked."
        )
    current = workspace
    while current:
        try:
            attributes = os.lstat(current).st_file_attributes
        except OSError as exc:
            raise PermissionError(
                "Tool requires an OS sandbox, but its workspace path is inaccessible; execution blocked."
            ) from exc
        if attributes & _FILE_ATTRIBUTE_REPARSE_POINT:
            raise PermissionError(
                "Tool requires an OS sandbox, but its workspace contains a reparse point; execution blocked."
            )
        parent = os.path.dirname(current)
        if parent == current:
            break
        current = parent
    neeman_root = _program_data_neeman_root()
    workspace_key = os.path.normcase(workspace)
    root_key = os.path.normcase(neeman_root)
    if (
        workspace_key == root_key
        or workspace_key.startswith(root_key + os.sep)
        or root_key.startswith(workspace_key + os.sep)
    ):
        raise PermissionError(
            "Tool requires an OS sandbox, but its workspace overlaps internal sandbox state; execution blocked."
        )
    return workspace


def _workspace_ancestors(workspace: str) -> list[str]:
    ancestors = []
    current = os.path.dirname(workspace)
    drive_root = os.path.splitdrive(workspace)[0] + os.sep
    while current:
        if os.path.normcase(current) == os.path.normcase(drive_root):
            break
        ancestors.append(current)
        parent = os.path.dirname(current)
        if parent == current:
            break
        current = parent
    return list(reversed(ancestors))


class WindowsAppContainerSession:
    """Own one AppContainer profile, process, pipes and temporary ACL grants."""

    def __init__(
        self,
        workspace_dir: Any,
        package_source: str,
        job: Any,
        *,
        interpreter: str | None = None,
    ) -> None:
        self._api = _api()
        self._job = job
        self._profile_name: str | None = None
        self._profile_sid: Any = None
        self._profile_sid_string: str | None = None
        self._capability_sid: Any = None
        self._workspace: str | None = None
        self._workspace_acl_granted = False
        self._run_base: str | None = None
        self._package_root: str | None = None
        self._temp_dir: str | None = None
        self._handles: dict[str, Any] = {
            "stdin_write": None,
            "stdout_read": None,
            "process": None,
        }
        self._stdout_closed = False
        self._process_exited = False
        self.cleanup_errors: list[str] = []
        try:
            self._setup(workspace_dir, package_source, interpreter)
        except BaseException:
            self.cleanup()
            raise

    def _setup(
        self,
        workspace_dir: Any,
        package_source: str,
        interpreter: str | None,
    ) -> None:
        api = self._api
        workspace = validate_workspace(workspace_dir)
        self._workspace = workspace
        runtime_root = ensure_runtime_snapshot(api, interpreter=interpreter)
        executable_name = os.path.basename(os.path.abspath(interpreter or sys.executable))
        executable = os.path.join(runtime_root, executable_name)
        if not os.path.isfile(executable):
            raise WindowsSandboxUnavailable(
                "Windows sandbox runtime interpreter is missing; execution blocked."
            )
        capability_sid_string = _capability_sid_string(api)
        self._capability_sid = api.sid_from_string(capability_sid_string)

        # Ancestor traversal is the only persistent permission reused across
        # executions. It grants traverse-only access to the sandbox capability
        # SID; file contents remain protected by each object's own DACL.
        for ancestor in _workspace_ancestors(workspace):
            if not api.has_allowed_ace(
                ancestor,
                self._capability_sid,
                required_mask=0x20,
            ):
                api.set_acl_entry(
                    ancestor,
                    self._capability_sid,
                    _GRANT_ACCESS,
                    _FILE_TRAVERSE_EXECUTE,
                    0,
                )

        neeman_root = _program_data_neeman_root()
        runs_root = os.path.join(neeman_root, "sandbox-runs")
        os.makedirs(runs_root, exist_ok=True)
        self._run_base = os.path.join(runs_root, f"run-{uuid.uuid4().hex}")
        os.makedirs(self._run_base)
        self._package_root = os.path.join(self._run_base, "package")
        os.makedirs(self._package_root)
        self._temp_dir = os.path.join(self._run_base, "temp")
        os.makedirs(self._temp_dir)

        package_source = os.path.abspath(package_source)
        if not os.path.isdir(package_source) or not os.path.isdir(
            os.path.join(package_source, "tools")
        ):
            raise WindowsSandboxUnavailable(
                "NE'EMAN package source is unavailable for the Windows sandbox; execution blocked."
            )
        shutil.copytree(
            package_source,
            os.path.join(self._package_root, "neeman"),
            ignore=shutil.ignore_patterns("__pycache__", "*.pyc"),
        )

        profile_name = f"NeemanSandbox.{uuid.uuid4().hex}"
        profile_sid = ctypes.c_void_p()
        hr = api.userenv.CreateAppContainerProfile(
            profile_name,
            profile_name,
            "NE'EMAN per-execution OS sandbox profile",
            None,
            0,
            ctypes.byref(profile_sid),
        )
        if (hr & 0xFFFFFFFF) != 0 or not profile_sid.value:
            raise WindowsSandboxUnavailable(
                f"CreateAppContainerProfile failed (HRESULT 0x{hr & 0xFFFFFFFF:08X}); execution blocked."
            )
        self._profile_name = profile_name
        self._profile_sid = profile_sid
        self._profile_sid_string = api.sid_to_string(profile_sid)
        # Windows redirects AppContainer temp writes beneath LOCALAPPDATA to
        # Packages\<profile>\AC\Temp.  Keep that redirected path inside the
        # private per-execution temp directory and grant it before launch.
        os.makedirs(
            os.path.join(
                self._temp_dir,
                "Packages",
                profile_name.lower(),
                "AC",
                "Temp",
            ),
            exist_ok=True,
        )

        # Grant the per-execution profile SID its narrow filesystem slice.
        api.set_acl_entry(
            self._run_base,
            profile_sid,
            _GRANT_ACCESS,
            _FILE_TRAVERSE_EXECUTE,
            0,
        )
        api.set_acl_entry(
            self._package_root,
            profile_sid,
            _GRANT_ACCESS,
            _FILE_READ_EXECUTE,
            _INHERITANCE_DIRECTORY,
        )
        api.set_acl_entry(
            self._temp_dir,
            profile_sid,
            _GRANT_ACCESS,
            _FILE_ALL_ACCESS,
            _INHERITANCE_DIRECTORY,
        )
        api.set_acl_entry(
            workspace,
            profile_sid,
            _GRANT_ACCESS,
            _FILE_ALL_ACCESS,
            _INHERITANCE_DIRECTORY,
        )
        self._workspace_acl_granted = True

        self._bootstrap = _WORKER_BOOTSTRAP.replace(
            "__PACKAGE_ROOT__",
            repr(self._package_root),
        )
        self._environment_block = self._build_environment_block()
        self._launch(executable, self._bootstrap, workspace)

    def _build_environment_block(self) -> bytes:
        from neeman.tools.sandbox import sanitize_environment

        assert self._workspace is not None and self._temp_dir is not None
        environment = dict(
            sanitize_environment(
                workspace_dir=self._workspace,
                temp_dir=self._temp_dir,
            )
        )
        environment.setdefault("SystemRoot", os.environ.get("SystemRoot", r"C:\Windows"))
        environment.setdefault("WINDIR", environment["SystemRoot"])
        if "SystemDrive" in os.environ:
            environment["SystemDrive"] = os.environ["SystemDrive"]
        for key in ("LOCALAPPDATA", "APPDATA", "PROFILE"):
            environment[key] = self._temp_dir
        environment["TEMP"] = self._temp_dir
        environment["TMP"] = self._temp_dir
        environment["TMPDIR"] = self._temp_dir
        environment["HOME"] = self._temp_dir
        environment["USERPROFILE"] = self._temp_dir
        normalized: dict[str, str] = {}
        for key, value in environment.items():
            if not isinstance(key, str) or not isinstance(value, str):
                raise WindowsSandboxUnavailable(
                    "Windows sandbox environment contains a non-string value; execution blocked."
                )
            if "\x00" in key or "\x00" in value or "=" in key or not key:
                raise WindowsSandboxUnavailable(
                    "Windows sandbox environment contains an invalid entry; execution blocked."
                )
            normalized[key.upper()] = value
        block = "\x00".join(
            f"{key}={value}" for key, value in sorted(normalized.items())
        ) + "\x00\x00"
        return block.encode("utf-16-le") + b"\x00\x00"

    def _launch(
        self,
        executable: str,
        bootstrap: str,
        workspace: str,
    ) -> None:
        api = self._api
        k32 = api.kernel32
        from ctypes import wintypes

        class _SecurityAttributes(ctypes.Structure):
            _fields_ = [
                ("nLength", wintypes.DWORD),
                ("lpSecurityDescriptor", ctypes.c_void_p),
                ("bInheritHandle", wintypes.BOOL),
            ]

        def create_pipe() -> tuple[Any, Any]:
            read_handle = wintypes.HANDLE()
            write_handle = wintypes.HANDLE()
            attributes = _SecurityAttributes()
            attributes.nLength = ctypes.sizeof(_SecurityAttributes)
            attributes.bInheritHandle = True
            if not k32.CreatePipe(
                ctypes.byref(read_handle),
                ctypes.byref(write_handle),
                ctypes.byref(attributes),
                65_536,
            ):
                api._raise("CreatePipe")
            return read_handle, write_handle

        stdin_read, stdin_write = create_pipe()
        stdout_read, stdout_write = create_pipe()
        stderr_nul = wintypes.HANDLE()
        nul_attributes = _SecurityAttributes()
        nul_attributes.nLength = ctypes.sizeof(_SecurityAttributes)
        nul_attributes.bInheritHandle = True
        stderr_nul = k32.CreateFileW(
            "NUL",
            0x40000000,  # GENERIC_WRITE
            0x00000003,  # FILE_SHARE_READ | FILE_SHARE_WRITE
            ctypes.byref(nul_attributes),
            3,  # OPEN_EXISTING
            0x80,  # FILE_ATTRIBUTE_NORMAL
            None,
        )
        invalid_handle = ctypes.c_void_p(-1).value
        if not stderr_nul or stderr_nul == invalid_handle:
            error = ctypes.get_last_error()
            for handle in (stdin_read, stdin_write, stdout_read, stdout_write):
                api.close_handle(handle)
            raise OSError(
                f"CreateFileW(NUL) failed with Windows error {error}: {ctypes.FormatError(error)}"
            )
        child_handles = {
            "stdin_read": stdin_read.value,
            "stdout_write": stdout_write.value,
            "stderr_nul": int(stderr_nul),
        }
        parent_handles = {
            "stdin_write": stdin_write.value,
            "stdout_read": stdout_read.value,
        }

        def make_inheritable(handle: Any) -> None:
            if not k32.SetHandleInformation(handle, _HANDLE_FLAG_INHERIT, _HANDLE_FLAG_INHERIT):
                api._raise("SetHandleInformation(inherit)")

        def make_non_inheritable(handle: Any) -> None:
            if not k32.SetHandleInformation(handle, _HANDLE_FLAG_INHERIT, 0):
                api._raise("SetHandleInformation(non-inherit)")

        attribute_buffer = None
        try:
            make_inheritable(stdin_read)
            make_non_inheritable(stdin_write)
            make_non_inheritable(stdout_read)
            make_inheritable(stdout_write)
            make_inheritable(stderr_nul)

            attribute_count = 2
            attribute_size = ctypes.c_size_t(0)
            k32.InitializeProcThreadAttributeList(
                None,
                attribute_count,
                0,
                ctypes.byref(attribute_size),
            )
            if attribute_size.value == 0:
                api._raise("InitializeProcThreadAttributeList(size)")
            attribute_buffer = ctypes.create_string_buffer(attribute_size.value)
            if not k32.InitializeProcThreadAttributeList(
                attribute_buffer,
                attribute_count,
                0,
                ctypes.byref(attribute_size),
            ):
                api._raise("InitializeProcThreadAttributeList")

            capability_entry = _SidAndAttributes()
            capability_entry.Sid = self._capability_sid.value
            capability_entry.Attributes = _SE_GROUP_ENABLED
            security = _SecurityCapabilities()
            security.AppContainerSid = self._profile_sid.value
            security.Capabilities = ctypes.cast(
                ctypes.byref(capability_entry),
                ctypes.c_void_p,
            )
            security.CapabilityCount = 1
            if not k32.UpdateProcThreadAttribute(
                attribute_buffer,
                0,
                _PROC_THREAD_ATTRIBUTE_SECURITY_CAPABILITIES,
                ctypes.byref(security),
                ctypes.sizeof(security),
                None,
                None,
            ):
                api._raise("UpdateProcThreadAttribute(SECURITY_CAPABILITIES)")

            handle_array = (wintypes.HANDLE * 3)(
                child_handles["stdin_read"],
                child_handles["stdout_write"],
                child_handles["stderr_nul"],
            )
            if not k32.UpdateProcThreadAttribute(
                attribute_buffer,
                0,
                _PROC_THREAD_ATTRIBUTE_HANDLE_LIST,
                ctypes.cast(handle_array, ctypes.c_void_p),
                ctypes.sizeof(handle_array),
                None,
                None,
            ):
                api._raise("UpdateProcThreadAttribute(HANDLE_LIST)")

            startup = _StartupInfoExW()
            startup.StartupInfo.cb = ctypes.sizeof(_StartupInfoExW)
            startup.StartupInfo.dwFlags = _STARTF_USESTDHANDLES
            startup.StartupInfo.hStdInput = child_handles["stdin_read"]
            startup.StartupInfo.hStdOutput = child_handles["stdout_write"]
            startup.StartupInfo.hStdError = child_handles["stderr_nul"]
            startup.lpAttributeList = ctypes.cast(attribute_buffer, ctypes.c_void_p)

            command_line = subprocess.list2cmdline(
                [executable, "-S", "-B", "-c", bootstrap]
            )
            command_buffer = ctypes.create_unicode_buffer(command_line)
            environment_buffer = ctypes.create_string_buffer(self._environment_block)

            process_info = _ProcessInformation()
            flags = (
                _EXTENDED_STARTUPINFO_PRESENT
                | _CREATE_UNICODE_ENVIRONMENT
                | _CREATE_NO_WINDOW
                | _CREATE_SUSPENDED
            )
            created = k32.CreateProcessW(
                executable,
                command_buffer,
                None,
                None,
                True,
                flags,
                ctypes.cast(environment_buffer, ctypes.c_void_p),
                workspace,
                ctypes.byref(startup),
                ctypes.byref(process_info),
            )
            if not created:
                api._raise("CreateProcessW(AppContainer)")
            self._handles["process"] = process_info.hProcess
            self._handles["stdin_write"] = parent_handles["stdin_write"]
            self._handles["stdout_read"] = parent_handles["stdout_read"]
            try:
                if self._job is not None:
                    self._job.assign(int(process_info.dwProcessId))
                if k32.ResumeThread(process_info.hThread) == 0xFFFFFFFF:
                    api._raise("ResumeThread")
            except BaseException:
                k32.TerminateProcess(process_info.hProcess, 1)
                api.close_handle(process_info.hThread)
                raise
            finally:
                api.close_handle(process_info.hThread)
        finally:
            if attribute_buffer is not None:
                k32.DeleteProcThreadAttributeList(attribute_buffer)
            for handle in child_handles.values():
                api.close_handle(handle)
            if wh := parent_handles.get("stdin_write"):
                if self._handles.get("stdin_write") != wh:
                    api.close_handle(wh)
            if rh := parent_handles.get("stdout_read"):
                if self._handles.get("stdout_read") != rh:
                    api.close_handle(rh)

    def _write_payload(self, payload: bytes) -> None:
        handle = self._handles.get("stdin_write")
        if handle is None:
            return
        api = self._api
        try:
            offset = 0
            while offset < len(payload):
                chunk = payload[offset : offset + 65_536]
                written = wintypes.DWORD(0)
                if not api.kernel32.WriteFile(
                    handle,
                    chunk,
                    len(chunk),
                    ctypes.byref(written),
                    None,
                ):
                    # The worker may have exited early; the process exit status
                    # and bounded response remain authoritative.
                    break
                if written.value == 0:
                    break
                offset += written.value
        finally:
            api.close_handle(handle)
            self._handles["stdin_write"] = None

    def _drain_stdout(self, output: bytearray, max_bytes: int) -> None:
        handle = self._handles.get("stdout_read")
        if handle is None or self._stdout_closed:
            return
        api = self._api
        while True:
            available = wintypes.DWORD(0)
            if not api.kernel32.PeekNamedPipe(
                handle,
                None,
                0,
                None,
                ctypes.byref(available),
                None,
            ):
                error = ctypes.get_last_error()
                if error in (_ERROR_BROKEN_PIPE, _ERROR_NO_DATA):
                    self._stdout_closed = True
                    return
                raise OSError(
                    f"PeekNamedPipe failed with Windows error {error}: {ctypes.FormatError(error)}"
                )
            if available.value == 0:
                return
            read_size = min(65_536, available.value)
            buffer = ctypes.create_string_buffer(read_size)
            bytes_read = wintypes.DWORD(0)
            if not api.kernel32.ReadFile(
                handle,
                buffer,
                read_size,
                ctypes.byref(bytes_read),
                None,
            ):
                error = ctypes.get_last_error()
                if error in (_ERROR_BROKEN_PIPE, _ERROR_NO_DATA):
                    self._stdout_closed = True
                    return
                raise OSError(
                    f"ReadFile failed with Windows error {error}: {ctypes.FormatError(error)}"
                )
            if bytes_read.value == 0:
                return
            output.extend(buffer.raw[: bytes_read.value])
            if len(output) > max_bytes:
                raise RuntimeError(
                    "AppContainer worker response exceeded the 1 MiB limit."
                )

    def communicate(self, payload: bytes, timeout: float) -> bytes:
        """Send one request and read a bounded response or fail closed."""
        from neeman.tools.sandbox import SANDBOX_MAX_OUTPUT_BYTES

        api = self._api
        deadline = time.monotonic() + timeout
        self._write_payload(payload)
        output = bytearray()
        try:
            while True:
                self._drain_stdout(output, SANDBOX_MAX_OUTPUT_BYTES)
                process_handle = self._handles.get("process")
                if process_handle is None:
                    raise RuntimeError("Windows sandbox process handle is missing.")
                wait = api.kernel32.WaitForSingleObject(process_handle, 0)
                if wait == _WAIT_OBJECT_0:
                    self._process_exited = True
                    break
                if time.monotonic() >= deadline:
                    self.terminate()
                    raise TimeoutError("Windows sandboxed tool execution timed out.")
                api.kernel32.WaitForSingleObject(process_handle, 10)
            # Drain any bytes buffered before process teardown closed the pipe.
            for _ in range(8):
                before = len(output)
                self._drain_stdout(output, SANDBOX_MAX_OUTPUT_BYTES)
                if len(output) == before:
                    break
        finally:
            self._close_stdout_handle()
        exit_code = wintypes.DWORD(0)
        if not api.kernel32.GetExitCodeProcess(
            self._handles["process"],
            ctypes.byref(exit_code),
        ):
            api._raise("GetExitCodeProcess")
        if exit_code.value != 0:
            raise RuntimeError(
                f"Windows AppContainer sandbox exited with status {exit_code.value}; execution failed closed."
            )
        return bytes(output)

    def _close_stdout_handle(self) -> None:
        handle = self._handles.get("stdout_read")
        if handle is not None:
            self._api.close_handle(handle)
            self._handles["stdout_read"] = None

    def terminate(self) -> None:
        if self._job is not None and getattr(self._job, "handle", None):
            try:
                self._job.terminate()
                return
            except Exception:
                pass
        handle = self._handles.get("process")
        if handle is not None:
            try:
                self._api.kernel32.TerminateProcess(handle, 1)
            except Exception:
                pass

    def cleanup(self) -> None:
        errors = self.cleanup_errors
        api = self._api
        try:
            self.terminate()
        except Exception as exc:
            errors.append(f"terminate failed: {exc}")
        process_handle = self._handles.get("process")
        if process_handle is not None:
            try:
                api.kernel32.WaitForSingleObject(process_handle, 2000)
            except Exception:
                pass
        for key in ("stdin_write", "stdout_read", "process"):
            handle = self._handles.get(key)
            if handle is not None:
                try:
                    api.close_handle(handle)
                except Exception:
                    pass
                self._handles[key] = None
        if self._workspace_acl_granted and self._workspace and self._profile_sid:
            try:
                api.set_acl_entry(
                    self._workspace,
                    self._profile_sid,
                    _REVOKE_ACCESS,
                    0,
                    0,
                )
            except Exception as exc:
                errors.append(f"workspace ACL revoke failed: {exc}")
            self._workspace_acl_granted = False
        if self._profile_name is not None:
            try:
                hr = api.userenv.DeleteAppContainerProfile(self._profile_name)
                if (hr & 0xFFFFFFFF) not in (0, 0x80070002, 0x80070003):
                    errors.append(
                        f"DeleteAppContainerProfile failed (HRESULT 0x{hr & 0xFFFFFFFF:08X})"
                    )
            except Exception as exc:
                errors.append(f"DeleteAppContainerProfile failed: {exc}")
            self._profile_name = None
        if self._profile_sid is not None:
            try:
                api.free_sid(self._profile_sid)
            except Exception:
                pass
            self._profile_sid = None
        if self._capability_sid is not None:
            try:
                api.free_sid(self._capability_sid)
            except Exception:
                pass
            self._capability_sid = None
        if self._run_base and os.path.isdir(self._run_base):
            shutil.rmtree(self._run_base, ignore_errors=True)
        self._run_base = None
