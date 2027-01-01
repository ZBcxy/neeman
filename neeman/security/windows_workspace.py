from __future__ import annotations

import ctypes
import os
import re
from pathlib import Path


class WindowsWorkspaceError(PermissionError):
    """Windows plan workspace creation or verification failed."""


_TRUSTED_INSTALLER_SID = (
    "S-1-5-80-956008885-3418522649-1831038044-1853292631-2271478464"
)
_SYSTEM_SID = "S-1-5-18"
_ADMINISTRATORS_SID = "S-1-5-32-544"
_OWNER_RIGHTS_SID = "S-1-3-4"

_FILE_READ_ATTRIBUTES = 0x80
_FILE_LIST_DIRECTORY = 0x1
_FILE_TRAVERSE = 0x20
_FILE_ADD_SUBDIRECTORY = 0x4
_READ_CONTROL = 0x20000
_SYNCHRONIZE = 0x100000
_FILE_ALL_ACCESS = 0x1F01FF

_TRAVERSE_DESIRED_ACCESS = (
    _FILE_LIST_DIRECTORY
    | _FILE_TRAVERSE
    | _FILE_READ_ATTRIBUTES
    | _READ_CONTROL
    | _SYNCHRONIZE
)
_TRAVERSE_CREATE_ACCESS = _TRAVERSE_DESIRED_ACCESS | _FILE_ADD_SUBDIRECTORY

_FILE_SHARE_ALL = 0x7
_OPEN_EXISTING = 3
_FILE_OPEN = 1
_FILE_CREATE = 2
_FILE_OPEN_IF = 3

_FILE_DIRECTORY_FILE = 0x00000001
_FILE_SYNCHRONOUS_IO_NONALERT = 0x00000020
_FILE_OPEN_REPARSE_POINT = 0x00200000
_FILE_FLAG_BACKUP_SEMANTICS = 0x02000000
_OBJ_CASE_INSENSITIVE = 0x40

_FILE_ATTRIBUTE_DIRECTORY = 0x10
_FILE_ATTRIBUTE_REPARSE_POINT = 0x400
_FILE_ATTRIBUTE_TAG_INFO_CLASS = 9

_OWNER_SECURITY_INFORMATION = 0x00000001
_DACL_SECURITY_INFORMATION = 0x00000004
_SE_FILE_OBJECT = 1
_SE_DACL_PROTECTED = 0x1000
_SDDL_REVISION_1 = 1

_ACCESS_ALLOWED_ACE_TYPE = 0
_ACCESS_DENIED_ACE_TYPE = 1
_ACCESS_ALLOWED_OBJECT_ACE_TYPE = 5
_ACE_OBJECT_TYPE_PRESENT = 0x1
_ACE_INHERITED_OBJECT_TYPE_PRESENT = 0x2
_INHERIT_ONLY_ACE = 0x8

# Rights on an ancestor that let an untrusted principal replace or redirect a
# workspace component. Create-child rights alone cannot remove an existing
# component, and drive roots grant create-folder rights to authenticated users
# by Windows default.
_DANGEROUS_ANCESTOR_RIGHTS = (
    0x00000040  # FILE_DELETE_CHILD
    | 0x00010000  # DELETE
    | 0x00040000  # WRITE_DAC
    | 0x00080000  # WRITE_OWNER
    | 0x10000000  # GENERIC_ALL
    | 0x40000000  # GENERIC_WRITE
)

_STATUS_OBJECT_NAME_NOT_FOUND = 0xC0000034
_STATUS_OBJECT_PATH_NOT_FOUND = 0xC000003A
_STATUS_OBJECT_NAME_COLLISION = 0xC0000035


if os.name == "nt":
    from ctypes import wintypes

    class _UnicodeString(ctypes.Structure):
        _fields_ = [
            ("Length", ctypes.c_ushort),
            ("MaximumLength", ctypes.c_ushort),
            ("Buffer", ctypes.c_void_p),
        ]

    class _ObjectAttributes(ctypes.Structure):
        _fields_ = [
            ("Length", wintypes.ULONG),
            ("RootDirectory", ctypes.c_void_p),
            ("ObjectName", ctypes.POINTER(_UnicodeString)),
            ("Attributes", wintypes.ULONG),
            ("SecurityDescriptor", ctypes.c_void_p),
            ("SecurityQualityOfService", ctypes.c_void_p),
        ]

    class _IoStatusBlock(ctypes.Structure):
        _fields_ = [
            ("Status", ctypes.c_void_p),
            ("Information", ctypes.c_void_p),
        ]

    class _FileAttributeTagInfo(ctypes.Structure):
        _fields_ = [
            ("FileAttributes", wintypes.DWORD),
            ("ReparseTag", wintypes.DWORD),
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

    class _TokenUser(ctypes.Structure):
        _fields_ = [("User", _SidAndAttributes)]

    class _FileDispositionInformation(ctypes.Structure):
        _fields_ = [("DeleteFile", ctypes.c_ubyte)]


class _WindowsWorkspaceApi:
    """ctypes bindings for handle-relative, reparse-point-aware directory access."""

    def __init__(self) -> None:
        if os.name != "nt":
            raise OSError("Windows workspace backend is only available on Windows.")
        self.kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
        self.advapi32 = ctypes.WinDLL("advapi32", use_last_error=True)
        self.ntdll = ctypes.WinDLL("ntdll")

        self.kernel32.CreateFileW.argtypes = [
            wintypes.LPCWSTR,
            wintypes.DWORD,
            wintypes.DWORD,
            ctypes.c_void_p,
            wintypes.DWORD,
            wintypes.DWORD,
            ctypes.c_void_p,
        ]
        self.kernel32.CreateFileW.restype = ctypes.c_void_p
        self.kernel32.CloseHandle.argtypes = [ctypes.c_void_p]
        self.kernel32.CloseHandle.restype = wintypes.BOOL
        self.kernel32.GetCurrentProcess.argtypes = []
        self.kernel32.GetCurrentProcess.restype = ctypes.c_void_p
        self.kernel32.LocalFree.argtypes = [ctypes.c_void_p]
        self.kernel32.LocalFree.restype = ctypes.c_void_p
        self.kernel32.GetFileInformationByHandleEx.argtypes = [
            ctypes.c_void_p,
            ctypes.c_int,
            ctypes.c_void_p,
            wintypes.DWORD,
        ]
        self.kernel32.GetFileInformationByHandleEx.restype = wintypes.BOOL

        self.ntdll.NtCreateFile.argtypes = [
            ctypes.POINTER(ctypes.c_void_p),
            wintypes.ULONG,
            ctypes.POINTER(_ObjectAttributes),
            ctypes.POINTER(_IoStatusBlock),
            ctypes.c_void_p,
            wintypes.ULONG,
            wintypes.ULONG,
            wintypes.ULONG,
            wintypes.ULONG,
            ctypes.c_void_p,
            wintypes.ULONG,
        ]
        self.ntdll.NtCreateFile.restype = wintypes.LONG
        self.ntdll.NtSetInformationFile.argtypes = [
            ctypes.c_void_p,
            ctypes.POINTER(_IoStatusBlock),
            ctypes.c_void_p,
            wintypes.ULONG,
            ctypes.c_int,
        ]
        self.ntdll.NtSetInformationFile.restype = wintypes.LONG

        self.advapi32.OpenProcessToken.argtypes = [
            ctypes.c_void_p,
            wintypes.DWORD,
            ctypes.POINTER(ctypes.c_void_p),
        ]
        self.advapi32.OpenProcessToken.restype = wintypes.BOOL
        self.advapi32.GetTokenInformation.argtypes = [
            ctypes.c_void_p,
            ctypes.c_int,
            ctypes.c_void_p,
            wintypes.DWORD,
            ctypes.POINTER(wintypes.DWORD),
        ]
        self.advapi32.GetTokenInformation.restype = wintypes.BOOL
        self.advapi32.ConvertSidToStringSidW.argtypes = [
            ctypes.c_void_p,
            ctypes.POINTER(ctypes.c_void_p),
        ]
        self.advapi32.ConvertSidToStringSidW.restype = wintypes.BOOL
        self.advapi32.ConvertStringSecurityDescriptorToSecurityDescriptorW.argtypes = [
            wintypes.LPCWSTR,
            wintypes.DWORD,
            ctypes.POINTER(ctypes.c_void_p),
            ctypes.POINTER(wintypes.ULONG),
        ]
        self.advapi32.ConvertStringSecurityDescriptorToSecurityDescriptorW.restype = (
            wintypes.BOOL
        )
        self.advapi32.GetSecurityInfo.argtypes = [
            ctypes.c_void_p,
            ctypes.c_int,
            wintypes.DWORD,
            ctypes.POINTER(ctypes.c_void_p),
            ctypes.POINTER(ctypes.c_void_p),
            ctypes.POINTER(ctypes.c_void_p),
            ctypes.POINTER(ctypes.c_void_p),
            ctypes.POINTER(ctypes.c_void_p),
        ]
        self.advapi32.GetSecurityInfo.restype = wintypes.DWORD
        self.advapi32.GetSecurityDescriptorControl.argtypes = [
            ctypes.c_void_p,
            ctypes.POINTER(wintypes.WORD),
            ctypes.POINTER(wintypes.DWORD),
        ]
        self.advapi32.GetSecurityDescriptorControl.restype = wintypes.BOOL
        self.advapi32.GetAce.argtypes = [
            ctypes.c_void_p,
            wintypes.DWORD,
            ctypes.POINTER(ctypes.c_void_p),
        ]
        self.advapi32.GetAce.restype = wintypes.BOOL
        self._current_user_sid: str | None = None

    @staticmethod
    def _winerror(what: str) -> WindowsWorkspaceError:
        error = ctypes.get_last_error()
        return WindowsWorkspaceError(
            f"{what} failed with Windows error {error}: {ctypes.FormatError(error)}"
        )

    def close_handle(self, handle: int | None) -> None:
        if handle:
            self.kernel32.CloseHandle(ctypes.c_void_p(handle))

    def current_user_sid(self) -> str:
        if self._current_user_sid is not None:
            return self._current_user_sid
        token = ctypes.c_void_p()
        if not self.advapi32.OpenProcessToken(
            self.kernel32.GetCurrentProcess(), 0x0008, ctypes.byref(token)
        ):
            raise self._winerror("OpenProcessToken")
        try:
            needed = wintypes.DWORD(0)
            self.advapi32.GetTokenInformation(token, 1, None, 0, ctypes.byref(needed))
            if needed.value == 0:
                raise self._winerror("GetTokenInformation")
            buffer = ctypes.create_string_buffer(needed.value)
            if not self.advapi32.GetTokenInformation(
                token, 1, buffer, needed.value, ctypes.byref(needed)
            ):
                raise self._winerror("GetTokenInformation")
            token_user = ctypes.cast(buffer, ctypes.POINTER(_TokenUser)).contents
            sid = self._sid_to_string(token_user.User.Sid)
        finally:
            self.close_handle(token.value)
        self._current_user_sid = sid
        return sid

    def _sid_to_string(self, sid: int | ctypes.c_void_p) -> str:
        pointer = ctypes.c_void_p()
        if not self.advapi32.ConvertSidToStringSidW(sid, ctypes.byref(pointer)):
            raise self._winerror("ConvertSidToStringSidW")
        try:
            return ctypes.wstring_at(pointer.value)
        finally:
            self.kernel32.LocalFree(pointer)

    def private_security_descriptor(self, user_sid: str) -> ctypes.c_void_p:
        sddl = (
            f"D:P(A;OICI;FA;;;SY)(A;OICI;FA;;;BA)(A;OICI;FA;;;{user_sid})"
        )
        descriptor = ctypes.c_void_p()
        size = wintypes.ULONG(0)
        if not self.advapi32.ConvertStringSecurityDescriptorToSecurityDescriptorW(
            sddl,
            _SDDL_REVISION_1,
            ctypes.byref(descriptor),
            ctypes.byref(size),
        ):
            raise self._winerror("ConvertStringSecurityDescriptorToSecurityDescriptorW")
        return descriptor

    def free_security_descriptor(self, descriptor: ctypes.c_void_p) -> None:
        if descriptor.value:
            self.kernel32.LocalFree(descriptor)

    def open_drive_root(self, path: str) -> int:
        for desired in (_TRAVERSE_CREATE_ACCESS, _TRAVERSE_DESIRED_ACCESS):
            handle = self.kernel32.CreateFileW(
                path,
                desired,
                _FILE_SHARE_ALL,
                None,
                _OPEN_EXISTING,
                _FILE_FLAG_BACKUP_SEMANTICS | _FILE_OPEN_REPARSE_POINT,
                None,
            )
            if handle not in (None, ctypes.c_void_p(-1).value, 0):
                return int(handle)
        raise self._winerror(f"CreateFileW({path})")

    def create_relative(
        self,
        parent: int,
        name: str,
        *,
        desired_access: int,
        disposition: int,
        security_descriptor: ctypes.c_void_p | None = None,
    ) -> tuple[int, int]:
        name_buffer = ctypes.create_unicode_buffer(name)
        unicode_name = _UnicodeString()
        unicode_name.Length = len(name) * ctypes.sizeof(ctypes.c_wchar)
        unicode_name.MaximumLength = (len(name) + 1) * ctypes.sizeof(ctypes.c_wchar)
        unicode_name.Buffer = ctypes.cast(name_buffer, ctypes.c_void_p)
        attributes = _ObjectAttributes()
        attributes.Length = ctypes.sizeof(_ObjectAttributes)
        attributes.RootDirectory = ctypes.c_void_p(parent)
        attributes.ObjectName = ctypes.pointer(unicode_name)
        attributes.Attributes = _OBJ_CASE_INSENSITIVE
        attributes.SecurityDescriptor = security_descriptor
        io_status = _IoStatusBlock()
        handle = ctypes.c_void_p()
        status = self.ntdll.NtCreateFile(
            ctypes.byref(handle),
            desired_access,
            ctypes.byref(attributes),
            ctypes.byref(io_status),
            None,
            0,
            _FILE_SHARE_ALL,
            disposition,
            _FILE_DIRECTORY_FILE
            | _FILE_SYNCHRONOUS_IO_NONALERT
            | _FILE_OPEN_REPARSE_POINT,
            None,
            0,
        )
        code = status & 0xFFFFFFFF
        return code, handle.value or 0

    def file_attributes(self, handle: int) -> int:
        info = _FileAttributeTagInfo()
        if not self.kernel32.GetFileInformationByHandleEx(
            ctypes.c_void_p(handle),
            _FILE_ATTRIBUTE_TAG_INFO_CLASS,
            ctypes.byref(info),
            ctypes.sizeof(info),
        ):
            raise self._winerror("GetFileInformationByHandleEx")
        return info.FileAttributes

    def security_info(
        self, handle: int
    ) -> tuple[str, list[tuple[str, int, int, bool]] | None, bool]:
        """Return (owner_sid, allow_aces, dacl_protected).

        allow_aces contains (sid, mask, ace_flags, inherit_only) for
        ACCESS_ALLOWED and ACCESS_ALLOWED_OBJECT ACEs.
        """
        owner = ctypes.c_void_p()
        dacl = ctypes.c_void_p()
        descriptor = ctypes.c_void_p()
        error = self.advapi32.GetSecurityInfo(
            ctypes.c_void_p(handle),
            _SE_FILE_OBJECT,
            _OWNER_SECURITY_INFORMATION | _DACL_SECURITY_INFORMATION,
            ctypes.byref(owner),
            None,
            ctypes.byref(dacl),
            None,
            ctypes.byref(descriptor),
        )
        if error:
            raise WindowsWorkspaceError(
                f"GetSecurityInfo failed with Windows error {error}: "
                f"{ctypes.FormatError(error)}"
            )
        try:
            owner_sid = self._sid_to_string(owner)
            control = wintypes.WORD(0)
            revision = wintypes.DWORD(0)
            if not self.advapi32.GetSecurityDescriptorControl(
                descriptor, ctypes.byref(control), ctypes.byref(revision)
            ):
                raise self._winerror("GetSecurityDescriptorControl")
            protected = bool(control.value & _SE_DACL_PROTECTED)
            if not dacl.value:
                return owner_sid, None, protected
            acl = ctypes.cast(dacl, ctypes.POINTER(_AclHeader)).contents
            allow_aces: list[tuple[str, int, int, bool]] = []
            for index in range(acl.AceCount):
                ace_pointer = ctypes.c_void_p()
                if not self.advapi32.GetAce(
                    dacl, index, ctypes.byref(ace_pointer)
                ):
                    raise self._winerror("GetAce")
                header = ctypes.cast(
                    ace_pointer, ctypes.POINTER(_AceHeader)
                ).contents
                if header.AceType not in (
                    _ACCESS_ALLOWED_ACE_TYPE,
                    _ACCESS_ALLOWED_OBJECT_ACE_TYPE,
                ):
                    continue
                mask = wintypes.DWORD.from_address(
                    ace_pointer.value + 4
                ).value
                if header.AceType == _ACCESS_ALLOWED_ACE_TYPE:
                    sid_address = ace_pointer.value + 8
                else:
                    object_flags = wintypes.DWORD.from_address(
                        ace_pointer.value + 8
                    ).value
                    offset = 12
                    if object_flags & _ACE_OBJECT_TYPE_PRESENT:
                        offset += 16
                    if object_flags & _ACE_INHERITED_OBJECT_TYPE_PRESENT:
                        offset += 16
                    sid_address = ace_pointer.value + offset
                sid = self._sid_to_string(ctypes.c_void_p(sid_address))
                allow_aces.append(
                    (
                        sid,
                        mask,
                        header.AceFlags,
                        bool(header.AceFlags & _INHERIT_ONLY_ACE),
                    )
                )
            return owner_sid, allow_aces, protected
        finally:
            if descriptor.value:
                self.kernel32.LocalFree(descriptor)

    def mark_for_delete(self, handle: int) -> None:
        io_status = _IoStatusBlock()
        info = _FileDispositionInformation(1)
        self.ntdll.NtSetInformationFile(
            ctypes.c_void_p(handle),
            ctypes.byref(io_status),
            ctypes.byref(info),
            ctypes.sizeof(info),
            4,  # FileDispositionInformation
        )


_API: _WindowsWorkspaceApi | None = None


def _api() -> _WindowsWorkspaceApi:
    global _API
    if _API is None:
        _API = _WindowsWorkspaceApi()
    return _API


def _trusted_owner_sids(user_sid: str) -> set[str]:
    return {user_sid, _SYSTEM_SID, _ADMINISTRATORS_SID, _TRUSTED_INSTALLER_SID}


def _trusted_principal_sids(user_sid: str) -> set[str]:
    return _trusted_owner_sids(user_sid) | {_OWNER_RIGHTS_SID}


def _validate_directory_handle(
    api: _WindowsWorkspaceApi,
    handle: int,
    *,
    user_sid: str,
    is_root: bool,
) -> None:
    attributes = api.file_attributes(handle)
    if attributes & _FILE_ATTRIBUTE_REPARSE_POINT:
        raise WindowsWorkspaceError(
            "Plan workspace root cannot be a symlink or junction and must "
            "contain only directories."
        )
    if not attributes & _FILE_ATTRIBUTE_DIRECTORY:
        raise WindowsWorkspaceError(
            "Plan workspace root cannot be a symlink or junction and must "
            "contain only directories."
        )
    owner, allow_aces, protected = api.security_info(handle)
    if owner not in _trusted_owner_sids(user_sid):
        raise WindowsWorkspaceError(
            "Plan workspace path has an ancestor owned by an untrusted principal."
        )
    if allow_aces is None:
        raise WindowsWorkspaceError(
            "Plan workspace path has an unsecured missing DACL."
        )
    trusted = _trusted_principal_sids(user_sid)
    effective = [ace for ace in allow_aces if not ace[3]]
    if is_root:
        untrusted = [ace for ace in effective if ace[0] not in trusted]
        if untrusted:
            raise WindowsWorkspaceError(
                "Plan workspace root must not be accessible by untrusted principals."
            )
        if not any(
            sid == user_sid and (mask & _FILE_ALL_ACCESS) == _FILE_ALL_ACCESS
            for sid, mask, _flags, _inherit_only in effective
        ):
            raise WindowsWorkspaceError(
                "Plan workspace root must grant the current user full control."
            )
        if not protected:
            # Protected is required for directories this backend creates; an
            # existing trusted-only root with inherited trusted ACEs is still
            # acceptable because inherited entries cannot be forged by another
            # principal.
            pass
        return
    for sid, mask, _flags, _inherit_only in effective:
        if sid in trusted:
            continue
        if mask & _DANGEROUS_ANCESTOR_RIGHTS:
            raise WindowsWorkspaceError(
                "Plan workspace path has an ancestor writable by an untrusted user."
            )


def create_private_plan_step_workspace(root: Path, leaf_name: str) -> Path:
    """Create a unique private leaf directory beneath root on Windows.

    Traversal and creation use NT directory handles relative to the handle of
    the already-verified parent. Every component is opened without following
    reparse points, checked for reparse attributes, trusted ownership, and
    acceptable DACL rights. The leaf is created with a protected DACL granting
    full control only to SYSTEM, Administrators, and the current user.
    """
    if os.name != "nt":
        raise OSError("Windows workspace backend is only available on Windows.")
    if (
        not isinstance(leaf_name, str)
        or not leaf_name
        or leaf_name in {".", ".."}
        or any(ch in leaf_name for ch in '\\/:*?"<>|')
    ):
        raise WindowsWorkspaceError("Invalid plan workspace directory name.")
    root = Path(os.path.abspath(os.fspath(root)))
    drive, tail = os.path.splitdrive(str(root))
    if not drive or drive.upper().startswith("\\\\") or not re.fullmatch(
        r"[A-Za-z]:", drive
    ):
        raise WindowsWorkspaceError(
            "Plan workspace root must be a local absolute drive path; "
            "UNC and device paths are rejected."
        )
    if not tail.startswith("\\"):
        raise WindowsWorkspaceError("Plan workspace root must be an absolute path.")
    components = [part for part in tail.split("\\") if part]
    if not components:
        raise WindowsWorkspaceError(
            "Plan workspace root cannot be a drive root; choose a private directory."
        )

    api = _api()
    user_sid = api.current_user_sid()
    private_descriptor = api.private_security_descriptor(user_sid)
    current_handle: int | None = None
    leaf_handle: int | None = None
    leaf_created = False
    try:
        current_handle = api.open_drive_root(drive + "\\")
        _validate_directory_handle(
            api, current_handle, user_sid=user_sid, is_root=False
        )
        for index, component in enumerate(components):
            is_root_component = index == len(components) - 1
            status, handle = api.create_relative(
                current_handle,
                component,
                desired_access=_TRAVERSE_CREATE_ACCESS,
                disposition=_FILE_OPEN,
            )
            if status == 0xC0000022:  # STATUS_ACCESS_DENIED on read-only dirs
                status, handle = api.create_relative(
                    current_handle,
                    component,
                    desired_access=_TRAVERSE_DESIRED_ACCESS,
                    disposition=_FILE_OPEN,
                )
                if status == 0:
                    # Opened without the right to create children; keep the
                    # handle for traversal, but creating a missing child later
                    # will fail closed with an access error.
                    pass
            if status in {
                _STATUS_OBJECT_NAME_NOT_FOUND,
                _STATUS_OBJECT_PATH_NOT_FOUND,
            }:
                status, handle = api.create_relative(
                    current_handle,
                    component,
                    desired_access=_TRAVERSE_CREATE_ACCESS,
                    disposition=_FILE_OPEN_IF,
                    security_descriptor=private_descriptor,
                )
            if status != 0:
                raise WindowsWorkspaceError(
                    f"Secure Windows workspace traversal failed for component "
                    f"'{component}' (NTSTATUS 0x{status:08X})."
                )
            if handle == 0:
                raise WindowsWorkspaceError(
                    "Secure Windows workspace traversal returned no handle."
                )
            try:
                _validate_directory_handle(
                    api,
                    handle,
                    user_sid=user_sid,
                    is_root=is_root_component,
                )
            except BaseException:
                api.close_handle(handle)
                raise
            api.close_handle(current_handle)
            current_handle = handle

        status, leaf_handle_value = api.create_relative(
            current_handle,
            leaf_name,
            desired_access=_TRAVERSE_CREATE_ACCESS | 0x10000,  # include DELETE
            disposition=_FILE_CREATE,
            security_descriptor=private_descriptor,
        )
        if status != 0 or leaf_handle_value == 0:
            if status == _STATUS_OBJECT_NAME_COLLISION:
                raise WindowsWorkspaceError(
                    "Plan step workspace already exists; refusing to reuse it."
                )
            raise WindowsWorkspaceError(
                f"Secure Windows workspace creation failed (NTSTATUS 0x{status:08X})."
            )
        leaf_handle = leaf_handle_value
        leaf_created = True
        try:
            attributes = api.file_attributes(leaf_handle)
            if (
                attributes & _FILE_ATTRIBUTE_REPARSE_POINT
                or not attributes & _FILE_ATTRIBUTE_DIRECTORY
            ):
                raise WindowsWorkspaceError(
                    "Plan step workspace is not a real directory."
                )
            owner, allow_aces, protected = api.security_info(leaf_handle)
            if owner not in _trusted_owner_sids(user_sid):
                raise WindowsWorkspaceError(
                    "Plan step workspace owner could not be verified."
                )
            if allow_aces is None or not protected:
                raise WindowsWorkspaceError(
                    "Plan step workspace DACL is not protected."
                )
            trusted = _trusted_principal_sids(user_sid)
            effective = [ace for ace in allow_aces if not ace[3]]
            if any(ace[0] not in trusted for ace in effective):
                raise WindowsWorkspaceError(
                    "Plan step workspace DACL grants access to an untrusted principal."
                )
            if not any(
                sid == user_sid and (mask & _FILE_ALL_ACCESS) == _FILE_ALL_ACCESS
                for sid, mask, _flags, _inherit_only in effective
            ):
                raise WindowsWorkspaceError(
                    "Plan step workspace does not grant the current user full control."
                )
        except BaseException:
            api.mark_for_delete(leaf_handle)
            raise
        return root / leaf_name
    except BaseException:
        if leaf_created and leaf_handle is not None:
            api.close_handle(leaf_handle)
            leaf_handle = None
        raise
    finally:
        if leaf_handle is not None:
            api.close_handle(leaf_handle)
        if current_handle is not None:
            api.close_handle(current_handle)
        api.free_security_descriptor(private_descriptor)
