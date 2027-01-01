from __future__ import annotations

import base64
import json
import os
import re
import shutil
import subprocess

from dataclasses import dataclass
from pathlib import Path
from typing import Any


class ACLSecurityError(RuntimeError):
    """Windows ACL 操作或验证失败。"""


class ACLRollbackError(ACLSecurityError):
    """ACL 修改失败，且原始 ACL 无法完整恢复。"""


@dataclass(frozen=True)
class ACLRule:
    sid: str
    rights: int
    access_type: str
    is_inherited: bool
    inheritance_flags: str
    propagation_flags: str


@dataclass(frozen=True)
class ACLReport:
    path: Path
    inheritance_protected: bool
    rules: tuple[ACLRule, ...]


class WindowsACLManager:
    """Neeman Windows 日志目录 ACL 管理器。

    仅管理指定日志目录及其内部文件。
    secure_directory() 会重建目标目录 DACL，并在失败时尝试恢复原始 DACL。
    """

    FULL_CONTROL = 2032127
    SYSTEM_SID = "S-1-5-18"
    ADMINISTRATORS_SID = "S-1-5-32-544"

    def __init__(
        self,
        logs_directory: str | Path,
        current_user_sid: str | None = None,
        icacls_path: str | None = None,
    ) -> None:
        if not self._is_windows():
            raise OSError("WindowsACLManager is only available on Windows.")

        self.logs_directory = self._normalize_safe_path(logs_directory)
        if not self.logs_directory.exists():
            raise FileNotFoundError(
                f"Log directory does not exist: {self.logs_directory}"
            )
        if not self.logs_directory.is_dir():
            raise NotADirectoryError(str(self.logs_directory))

        self.powershell_path = shutil.which("powershell.exe")
        if not self.powershell_path:
            raise ACLSecurityError("Windows PowerShell was not found.")

        self.icacls_path = icacls_path or shutil.which("icacls.exe")
        if not self.icacls_path:
            raise ACLSecurityError("icacls.exe was not found.")

        self.current_user_sid = (
            current_user_sid
            if current_user_sid is not None
            else self._get_current_user_sid()
        )
        self._validate_sid(self.current_user_sid)

        if self.current_user_sid in {
            self.SYSTEM_SID,
            self.ADMINISTRATORS_SID,
        }:
            raise ACLSecurityError(
                "Current user SID conflicts with a built-in security principal."
            )

        self.allowed_sids = {
            self.SYSTEM_SID,
            self.ADMINISTRATORS_SID,
            self.current_user_sid,
        }

    # ------------------------------------------------------------------
    # Path and platform security
    # ------------------------------------------------------------------

    @staticmethod
    def _is_windows() -> bool:
        return os.name == "nt"

    @staticmethod
    def _normalize_safe_path(path: str | Path) -> Path:
        """转为绝对路径，并拒绝路径链中已存在的 Symlink/Junction。

        这项检查不能消除检查与使用之间的 TOCTOU 竞态；调用方仍应限制
        日志目录的写权限，并避免不可信进程替换目录。
        """
        candidate = Path(
            os.path.abspath(os.fspath(Path(path).expanduser()))
        )

        for component in reversed((candidate, *candidate.parents)):
            try:
                if component.is_symlink():
                    raise ACLSecurityError(
                        f"Symbolic links are not allowed: {component}"
                    )

                is_junction = getattr(component, "is_junction", None)
                if callable(is_junction) and is_junction():
                    raise ACLSecurityError(
                        f"Directory junctions are not allowed: {component}"
                    )
            except OSError as exc:
                raise ACLSecurityError(
                    f"Could not safely inspect path component: {component}"
                ) from exc

        return candidate

    def _recheck_directory(self) -> Path:
        target = self._normalize_safe_path(self.logs_directory)
        if target != self.logs_directory:
            raise ACLSecurityError("Configured log directory path changed.")
        if not target.exists() or not target.is_dir():
            raise ACLSecurityError(
                f"Log directory is missing or is not a directory: {target}"
            )
        return target

    # ------------------------------------------------------------------
    # SID and process helpers
    # ------------------------------------------------------------------

    @staticmethod
    def _validate_sid(sid: str) -> None:
        if not isinstance(sid, str):
            raise TypeError("SID must be a string.")
        if not re.fullmatch(r"S-\d+(?:-\d+)+", sid):
            raise ValueError(f"Invalid SID: {sid}")

    @staticmethod
    def _encode_command(script: str) -> str:
        return base64.b64encode(
            script.encode("utf-16le")
        ).decode("ascii")

    @staticmethod
    def _path_expression(path: Path) -> str:
        encoded = base64.b64encode(
            str(path).encode("utf-8")
        ).decode("ascii")
        return (
            "[System.Text.Encoding]::UTF8.GetString("
            f"[System.Convert]::FromBase64String('{encoded}')"
            ")"
        )

    @staticmethod
    def _windows_powershell_environment() -> dict[str, str]:
        """Build an isolated module search path for Windows PowerShell 5.1.

        A PowerShell 7 parent process may pass its own PSModulePath to Python.
        Reusing that value in powershell.exe 5.1 can load incompatible module
        format data and cause duplicate ObjectSecurity type-data errors.
        Keep the child process on the Windows PowerShell module roots only.
        """
        env = os.environ.copy()
        system_root = os.environ.get("SystemRoot", r"C:\Windows")
        program_files = os.environ.get("ProgramFiles", r"C:\Program Files")
        program_files_x86 = os.environ.get(
            "ProgramFiles(x86)", r"C:\Program Files (x86)"
        )
        module_roots = [
            str(Path(system_root) / "System32" / "WindowsPowerShell" / "v1.0" / "Modules"),
            str(Path(program_files) / "WindowsPowerShell" / "Modules"),
            str(Path(program_files_x86) / "WindowsPowerShell" / "Modules"),
        ]
        env["PSModulePath"] = os.pathsep.join(module_roots)
        return env

    def _run_powershell(self, script: str) -> str:
        # Import explicitly rather than relying on module auto-loading. The
        # child environment is isolated from PowerShell 7's module paths.
        wrapped_script = (
            "$ErrorActionPreference = 'Stop'\n"
            "Import-Module Microsoft.PowerShell.Security -ErrorAction Stop\n"
            + script
        )
        try:
            result = subprocess.run(
                [
                    self.powershell_path,
                    "-NoProfile",
                    "-NonInteractive",
                    "-EncodedCommand",
                    self._encode_command(wrapped_script),
                ],
                env=self._windows_powershell_environment(),
                capture_output=True,
                text=True,
                encoding="utf-8",
                errors="replace",
                timeout=20,
                check=False,
            )
        except subprocess.TimeoutExpired as exc:
            raise ACLSecurityError(
                "Windows PowerShell ACL operation timed out."
            ) from exc
        except OSError as exc:
            raise ACLSecurityError(
                f"Could not start Windows PowerShell: {exc}"
            ) from exc
        if result.returncode != 0:
            detail = result.stderr.strip() or result.stdout.strip()
            raise ACLSecurityError(
                f"PowerShell ACL operation failed: {detail}"
            )
        return result.stdout.strip()

    def _get_current_user_sid(self) -> str:
        script = r"""
$ErrorActionPreference = 'Stop'
[System.Security.Principal.WindowsIdentity]::GetCurrent().User.Value
"""
        sid = self._run_powershell(script).strip()
        self._validate_sid(sid)
        return sid

    def _run_icacls(self, *arguments: str) -> str:
        result = subprocess.run(
            [self.icacls_path, *arguments],
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=20,
            check=False,
        )
        if result.returncode != 0:
            detail = result.stderr.strip() or result.stdout.strip()
            raise ACLSecurityError(f"icacls operation failed: {detail}")
        return result.stdout.strip()

    # ------------------------------------------------------------------
    # ACL inspection and parsing
    # ------------------------------------------------------------------

    def _inspect(self, path: Path) -> ACLReport:
        path = self._normalize_safe_path(path)
        path_expression = self._path_expression(path)

        script = rf"""
$ErrorActionPreference = 'Stop'
$targetPath = {path_expression}
$acl = Get-Acl -LiteralPath $targetPath
$rules = @(
    $acl.GetAccessRules(
        $true,
        $true,
        [System.Security.Principal.SecurityIdentifier]
    ) | ForEach-Object {{
        [PSCustomObject]@{{
            Sid = $_.IdentityReference.Value
            Rights = [int]$_.FileSystemRights
            AccessType = $_.AccessControlType.ToString()
            IsInherited = [bool]$_.IsInherited
            InheritanceFlags = $_.InheritanceFlags.ToString()
            PropagationFlags = $_.PropagationFlags.ToString()
        }}
    }}
)
$result = [PSCustomObject]@{{
    InheritanceProtected = [bool]$acl.AreAccessRulesProtected
    Rules = $rules
}}
ConvertTo-Json -InputObject $result -Depth 5 -Compress
"""
        output = self._run_powershell(script)

        try:
            data: dict[str, Any] = json.loads(output)
            raw_rules = data.get("Rules", [])

            # PowerShell/JSON 在单元素数组场景可能产生对象形态；
            # 统一为列表，空值也统一为空列表。
            if raw_rules is None:
                raw_rules = []
            elif isinstance(raw_rules, dict):
                raw_rules = [raw_rules]
            elif not isinstance(raw_rules, list):
                raise TypeError("Rules must be a JSON array or object.")

            rules = tuple(
                ACLRule(
                    sid=str(item["Sid"]),
                    rights=int(item["Rights"]),
                    access_type=str(item["AccessType"]),
                    is_inherited=bool(item["IsInherited"]),
                    inheritance_flags=str(item["InheritanceFlags"]),
                    propagation_flags=str(item["PropagationFlags"]),
                )
                for item in raw_rules
            )

            protected = data["InheritanceProtected"]
            if not isinstance(protected, bool):
                raise TypeError("InheritanceProtected must be a boolean.")

            return ACLReport(
                path=path,
                inheritance_protected=protected,
                rules=rules,
            )
        except (
            AttributeError,
            KeyError,
            TypeError,
            ValueError,
            json.JSONDecodeError,
        ) as exc:
            raise ACLSecurityError(
                f"Could not parse ACL information for {path}"
            ) from exc

    # ------------------------------------------------------------------
    # ACL validation
    # ------------------------------------------------------------------

    def _validate_allowed_rules(
        self,
        report: ACLReport,
        *,
        inherited: bool,
        directory: bool,
    ) -> None:
        if len(report.rules) != len(self.allowed_sids):
            raise ACLSecurityError(
                f"Unexpected ACL rule count for {report.path}. "
                f"Expected {len(self.allowed_sids)}, found {len(report.rules)}."
            )

        found_sids: set[str] = set()

        for rule in report.rules:
            if rule.sid not in self.allowed_sids:
                raise ACLSecurityError(
                    f"Unexpected ACL principal: {rule.sid}"
                )
            if rule.sid in found_sids:
                raise ACLSecurityError(
                    f"Duplicate ACL rule: {rule.sid}"
                )
            found_sids.add(rule.sid)

            if rule.rights != self.FULL_CONTROL:
                raise ACLSecurityError(
                    f"Unexpected permissions for SID {rule.sid}."
                )
            if rule.access_type != "Allow":
                raise ACLSecurityError(
                    f"Unexpected access type for SID {rule.sid}."
                )
            if rule.is_inherited != inherited:
                raise ACLSecurityError(
                    f"Unexpected inheritance state for SID {rule.sid}."
                )

            # PowerShell/.NET renders an empty [InheritanceFlags] enum as
            # the literal string "None". Treat that as an empty flag set;
            # do not interpret it as an actual named inheritance flag.
            raw_flags = rule.inheritance_flags.strip()
            flags = (
                set()
                if not raw_flags or raw_flags.casefold() == "none"
                else {
                    item.strip()
                    for item in raw_flags.split(",")
                    if item.strip()
                }
            )
            expected_flags = (
                {"ContainerInherit", "ObjectInherit"}
                if directory
                else set()
            )
            if flags != expected_flags:
                raise ACLSecurityError(
                    f"Unexpected inheritance flags for SID {rule.sid}."
                )
            if rule.propagation_flags != "None":
                raise ACLSecurityError(
                    f"Unexpected propagation flags for SID {rule.sid}."
                )

        if found_sids != self.allowed_sids:
            raise ACLSecurityError(
                "ACL does not contain exactly the required principals."
            )

    # ------------------------------------------------------------------
    # Public verification
    # ------------------------------------------------------------------

    def verify_directory(
        self,
        path: str | Path | None = None,
    ) -> ACLReport:
        target = self._recheck_directory()
        if path is not None:
            requested = self._normalize_safe_path(path)
            if requested != target:
                raise ACLSecurityError(
                    "Only the configured log directory can be verified here."
                )

        report = self._inspect(target)
        if not report.inheritance_protected:
            raise ACLSecurityError(
                "Log directory still inherits permissions from its parent."
            )

        self._validate_allowed_rules(
            report,
            inherited=False,
            directory=True,
        )
        return report

    def verify_file(self, path: str | Path) -> ACLReport:
        """验证日志文件继承日志目录 ACL，不修改文件权限。"""
        directory = self._recheck_directory()
        target = self._normalize_safe_path(path)

        try:
            target.relative_to(directory)
        except ValueError as exc:
            raise ACLSecurityError(
                "File is outside the configured log directory."
            ) from exc

        # 防止路径链中存在符号链接/Junction，并再次确认边界。
        target = self._normalize_safe_path(target)
        try:
            target.relative_to(directory)
        except ValueError as exc:
            raise ACLSecurityError(
                "File path escaped the configured log directory."
            ) from exc

        if not target.exists() or not target.is_file():
            raise FileNotFoundError(str(target))

        report = self._inspect(target)
        if report.inheritance_protected:
            raise ACLSecurityError(
                "Log file does not inherit permissions from its directory."
            )

        self._validate_allowed_rules(
            report,
            inherited=True,
            directory=False,
        )
        return report

    # ------------------------------------------------------------------
    # Transaction-like ACL hardening with best-effort rollback
    # ------------------------------------------------------------------

    def _apply_secure_dacl_and_get_backup(self, target: Path) -> str:
        """保存原始 DACL，再以精确规则重建目录 DACL。"""
        path_expression = self._path_expression(target)
        sid_literals = ", ".join(
            f"'{sid}'"
            for sid in (
                self.SYSTEM_SID,
                self.ADMINISTRATORS_SID,
                self.current_user_sid,
            )
        )

        script = rf"""
$ErrorActionPreference = 'Stop'
$targetPath = {path_expression}
$originalAcl = Get-Acl -LiteralPath $targetPath
$backupSddl = $originalAcl.GetSecurityDescriptorSddlForm(
    [System.Security.AccessControl.AccessControlSections]::Access
)

try {{
    $newAcl = New-Object System.Security.AccessControl.DirectorySecurity
    $newAcl.SetAccessRuleProtection($true, $false)

    $sidValues = @({sid_literals})
    foreach ($sidValue in $sidValues) {{
        $sid = [System.Security.Principal.SecurityIdentifier]::new($sidValue)
        # Use the numeric value of the Flags enum (ContainerInherit=1,
        # ObjectInherit=2) instead of PowerShell's -bor operator. This avoids
        # PowerShell 5.1 argument/array coercion in constructor expressions.
        $inheritance = [System.Security.AccessControl.InheritanceFlags]3
        $rule = [System.Security.AccessControl.FileSystemAccessRule]::new(
            $sid,
            [System.Security.AccessControl.FileSystemRights]::FullControl,
            $inheritance,
            [System.Security.AccessControl.PropagationFlags]::None,
            [System.Security.AccessControl.AccessControlType]::Allow
        )
        [void]$newAcl.AddAccessRule($rule)
    }}

    Set-Acl -LiteralPath $targetPath -AclObject $newAcl
    [PSCustomObject]@{{ BackupSddl = $backupSddl }} |
        ConvertTo-Json -Compress
}}
catch {{
    try {{
        $restoreAcl = Get-Acl -LiteralPath $targetPath
        $restoreAcl.SetSecurityDescriptorSddlForm(
            $backupSddl,
            [System.Security.AccessControl.AccessControlSections]::Access
        )
        Set-Acl -LiteralPath $targetPath -AclObject $restoreAcl
    }}
    catch {{
        throw "ACL apply failed and in-script rollback failed: $($_.Exception.Message)"
    }}
    throw
}}
"""
        output = self._run_powershell(script)
        try:
            data = json.loads(output)
            backup_sddl = data["BackupSddl"]
            if not isinstance(backup_sddl, str) or not backup_sddl:
                raise ValueError("Missing backup SDDL.")
            return backup_sddl
        except (json.JSONDecodeError, KeyError, TypeError, ValueError) as exc:
            raise ACLSecurityError(
                "Could not retrieve the original ACL backup."
            ) from exc

    def _restore_dacl(self, target: Path, backup_sddl: str) -> None:
        path_expression = self._path_expression(target)
        backup_encoded = base64.b64encode(
            backup_sddl.encode("utf-8")
        ).decode("ascii")

        script = rf"""
$ErrorActionPreference = 'Stop'
$targetPath = {path_expression}
$backupSddl = [System.Text.Encoding]::UTF8.GetString(
    [System.Convert]::FromBase64String('{backup_encoded}')
)
$restoreAcl = Get-Acl -LiteralPath $targetPath
$restoreAcl.SetSecurityDescriptorSddlForm(
    $backupSddl,
    [System.Security.AccessControl.AccessControlSections]::Access
)
Set-Acl -LiteralPath $targetPath -AclObject $restoreAcl
"""
        self._run_powershell(script)

    def secure_directory(self) -> ACLReport:
        """安全重建日志目录 DACL，验证失败时尝试恢复原始 DACL。

        这是会真实修改 Windows ACL 的操作。建议先在独立临时目录验证。
        回滚只针对 DACL（Access 部分）；不修改 Owner、Group 或 SACL。
        """
        target = self._recheck_directory()

        # 在修改前确认路径仍是原配置路径，并保存原始 DACL。
        backup_sddl: str | None = None
        try:
            backup_sddl = self._apply_secure_dacl_and_get_backup(target)

            # 修改完成后再次复核路径，随后验证最终 DACL。
            self._recheck_directory()
            return self.verify_directory()
        except Exception as original_error:
            if backup_sddl is None:
                # PowerShell 内部在 Set-Acl 失败时也会尝试回滚；
                # 但如果连备份都未能可靠返回，则不能声称已恢复。
                raise ACLSecurityError(
                    "ACL hardening failed before a usable backup was returned. "
                    "Inspect the directory ACL manually before retrying."
                ) from original_error

            try:
                self._recheck_directory()
                self._restore_dacl(target, backup_sddl)
            except Exception as rollback_error:
                raise ACLRollbackError(
                    "ACL hardening failed and rollback also failed. "
                    "The directory ACL may be in a partially modified state. "
                    f"Original error: {original_error}; "
                    f"rollback error: {rollback_error}"
                ) from rollback_error

            raise ACLSecurityError(
                "ACL hardening failed; the original DACL was restored. "
                f"Cause: {original_error}"
            ) from original_error
