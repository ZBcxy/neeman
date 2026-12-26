
import base64
from pathlib import Path

import pytest

from aether.security.windows_acl import (
    ACLReport,
    ACLRule,
    ACLSecurityError,
    WindowsACLManager,
)


TEST_USER_SID = "S-1-5-21-111-222-333-1001"


@pytest.fixture(autouse=True)
def mock_windows_executables(monkeypatch):
    """模拟 Windows 可执行文件路径，避免测试依赖宿主操作系统。"""
    def mock_which(name):
        if name == "powershell.exe":
            return r"C:\Windows\System32\WindowsPowerShell\v1.0\powershell.exe"
        if name == "icacls.exe":
            return r"C:\Windows\System32\icacls.exe"
        return None

    monkeypatch.setattr(
        "aether.security.windows_acl.shutil.which",
        mock_which,
    )



def make_manager(monkeypatch, logs_directory: Path) -> WindowsACLManager:
    """创建测试用 ACL 管理器，不执行真实系统权限修改。"""
    monkeypatch.setattr(
        WindowsACLManager,
        "_is_windows",
        staticmethod(lambda: True),
    )

    return WindowsACLManager(
        logs_directory=logs_directory,
        current_user_sid=TEST_USER_SID,
        icacls_path=r"C:\Windows\System32\icacls.exe",
    )


def make_valid_report(
    manager: WindowsACLManager,
    *,
    inherited: bool = False,
    directory: bool = True,
) -> ACLReport:
    """构造符合预期的 ACL 报告。"""
    inheritance_flags = (
        "ContainerInherit, ObjectInherit"
        if directory
        else "None"
    )

    rules = tuple(
        ACLRule(
            sid=sid,
            rights=manager.FULL_CONTROL,
            access_type="Allow",
            is_inherited=inherited,
            inheritance_flags=inheritance_flags,
            propagation_flags="None",
        )
        for sid in sorted(manager.allowed_sids)
    )

    return ACLReport(
        path=manager.logs_directory,
        inheritance_protected=not inherited,
        rules=rules,
    )


def test_manager_initialization(tmp_path, monkeypatch):
    logs_directory = tmp_path / "logs"
    logs_directory.mkdir()

    manager = make_manager(monkeypatch, logs_directory)

    assert manager.logs_directory == logs_directory
    assert manager.current_user_sid == TEST_USER_SID
    assert manager.icacls_path == r"C:\Windows\System32\icacls.exe"

    assert manager.allowed_sids == {
        "S-1-5-18",
        "S-1-5-32-544",
        TEST_USER_SID,
    }


def test_manager_rejects_invalid_user_sid(tmp_path, monkeypatch):
    monkeypatch.setattr(
        WindowsACLManager,
        "_is_windows",
        staticmethod(lambda: True),
    )

    logs_directory = tmp_path / "logs"
    logs_directory.mkdir()

    with pytest.raises(ValueError, match="Invalid SID"):
        WindowsACLManager(
            logs_directory=logs_directory,
            current_user_sid="invalid-sid",
            icacls_path=r"C:\Windows\System32\icacls.exe",
        )


def test_manager_rejects_system_sid_as_current_user(tmp_path, monkeypatch):
    monkeypatch.setattr(
        WindowsACLManager,
        "_is_windows",
        staticmethod(lambda: True),
    )

    logs_directory = tmp_path / "logs"
    logs_directory.mkdir()

    with pytest.raises(ACLSecurityError):
        WindowsACLManager(
            logs_directory=logs_directory,
            current_user_sid="S-1-5-18",
            icacls_path=r"C:\Windows\System32\icacls.exe",
        )


def test_normalize_safe_path_returns_absolute_path(tmp_path):
    candidate = tmp_path / "logs"

    normalized = WindowsACLManager._normalize_safe_path(candidate)

    assert normalized.is_absolute()
    assert normalized == candidate


def test_normalize_safe_path_rejects_symlink(tmp_path, monkeypatch):
    candidate = tmp_path / "logs"
    original_is_symlink = Path.is_symlink

    def mocked_is_symlink(self):
        if self == candidate:
            return True
        return original_is_symlink(self)

    monkeypatch.setattr(Path, "is_symlink", mocked_is_symlink)

    with pytest.raises(ACLSecurityError):
        WindowsACLManager._normalize_safe_path(candidate)


def test_normalize_safe_path_rejects_junction(tmp_path, monkeypatch):
    if not hasattr(Path, "is_junction"):
        pytest.skip("Path.is_junction is unavailable")

    candidate = tmp_path / "logs"
    original_is_junction = Path.is_junction

    def mocked_is_junction(self):
        if self == candidate:
            return True
        return original_is_junction(self)

    monkeypatch.setattr(Path, "is_junction", mocked_is_junction)

    with pytest.raises(ACLSecurityError):
        WindowsACLManager._normalize_safe_path(candidate)


def test_encode_command_uses_utf16le_base64():
    command = "Write-Output 'Aether'"

    encoded = WindowsACLManager._encode_command(command)

    decoded = base64.b64decode(encoded).decode("utf-16le")

    assert decoded == command


def test_valid_directory_acl_rules_are_accepted(tmp_path, monkeypatch):
    logs_directory = tmp_path / "logs"
    logs_directory.mkdir()

    manager = make_manager(monkeypatch, logs_directory)
    report = make_valid_report(manager, directory=True)

    manager._validate_allowed_rules(
        report,
        inherited=False,
        directory=True,
    )


def test_acl_rejects_unexpected_principal(tmp_path, monkeypatch):
    logs_directory = tmp_path / "logs"
    logs_directory.mkdir()

    manager = make_manager(monkeypatch, logs_directory)
    report = make_valid_report(manager)

    rules = list(report.rules)
    rules[0] = ACLRule(
        sid="S-1-5-99-999",
        rights=manager.FULL_CONTROL,
        access_type="Allow",
        is_inherited=False,
        inheritance_flags="ContainerInherit, ObjectInherit",
        propagation_flags="None",
    )

    invalid_report = ACLReport(
        path=report.path,
        inheritance_protected=True,
        rules=tuple(rules),
    )

    with pytest.raises(ACLSecurityError, match="Unexpected ACL principal"):
        manager._validate_allowed_rules(
            invalid_report,
            inherited=False,
            directory=True,
        )


def test_acl_rejects_duplicate_principal(tmp_path, monkeypatch):
    logs_directory = tmp_path / "logs"
    logs_directory.mkdir()

    manager = make_manager(monkeypatch, logs_directory)
    report = make_valid_report(manager)

    rules = list(report.rules)
    rules[-1] = ACLRule(
        sid=rules[0].sid,
        rights=manager.FULL_CONTROL,
        access_type="Allow",
        is_inherited=False,
        inheritance_flags="ContainerInherit, ObjectInherit",
        propagation_flags="None",
    )

    invalid_report = ACLReport(
        path=report.path,
        inheritance_protected=True,
        rules=tuple(rules),
    )

    with pytest.raises(ACLSecurityError, match="Duplicate ACL rule"):
        manager._validate_allowed_rules(
            invalid_report,
            inherited=False,
            directory=True,
        )


def test_acl_rejects_incomplete_permissions(tmp_path, monkeypatch):
    logs_directory = tmp_path / "logs"
    logs_directory.mkdir()

    manager = make_manager(monkeypatch, logs_directory)
    report = make_valid_report(manager)

    rules = list(report.rules)
    original = rules[0]

    rules[0] = ACLRule(
        sid=original.sid,
        rights=1,
        access_type=original.access_type,
        is_inherited=original.is_inherited,
        inheritance_flags=original.inheritance_flags,
        propagation_flags=original.propagation_flags,
    )

    invalid_report = ACLReport(
        path=report.path,
        inheritance_protected=True,
        rules=tuple(rules),
    )

    with pytest.raises(ACLSecurityError, match="Unexpected permissions"):
        manager._validate_allowed_rules(
            invalid_report,
            inherited=False,
            directory=True,
        )


def test_acl_rejects_deny_rule(tmp_path, monkeypatch):
    logs_directory = tmp_path / "logs"
    logs_directory.mkdir()

    manager = make_manager(monkeypatch, logs_directory)
    report = make_valid_report(manager)

    rules = list(report.rules)
    original = rules[0]

    rules[0] = ACLRule(
        sid=original.sid,
        rights=original.rights,
        access_type="Deny",
        is_inherited=original.is_inherited,
        inheritance_flags=original.inheritance_flags,
        propagation_flags=original.propagation_flags,
    )

    invalid_report = ACLReport(
        path=report.path,
        inheritance_protected=True,
        rules=tuple(rules),
    )

    with pytest.raises(ACLSecurityError, match="Unexpected access type"):
        manager._validate_allowed_rules(
            invalid_report,
            inherited=False,
            directory=True,
        )


def test_acl_rejects_wrong_inheritance_state(tmp_path, monkeypatch):
    logs_directory = tmp_path / "logs"
    logs_directory.mkdir()

    manager = make_manager(monkeypatch, logs_directory)
    report = make_valid_report(manager)

    rules = list(report.rules)
    original = rules[0]

    rules[0] = ACLRule(
        sid=original.sid,
        rights=original.rights,
        access_type=original.access_type,
        is_inherited=True,
        inheritance_flags=original.inheritance_flags,
        propagation_flags=original.propagation_flags,
    )

    invalid_report = ACLReport(
        path=report.path,
        inheritance_protected=True,
        rules=tuple(rules),
    )

    with pytest.raises(ACLSecurityError, match="Unexpected inheritance state"):
        manager._validate_allowed_rules(
            invalid_report,
            inherited=False,
            directory=True,
        )


def test_acl_rejects_wrong_directory_inheritance_flags(tmp_path, monkeypatch):
    logs_directory = tmp_path / "logs"
    logs_directory.mkdir()

    manager = make_manager(monkeypatch, logs_directory)
    report = make_valid_report(manager)

    rules = list(report.rules)
    original = rules[0]

    rules[0] = ACLRule(
        sid=original.sid,
        rights=original.rights,
        access_type=original.access_type,
        is_inherited=original.is_inherited,
        inheritance_flags="None",
        propagation_flags=original.propagation_flags,
    )

    invalid_report = ACLReport(
        path=report.path,
        inheritance_protected=True,
        rules=tuple(rules),
    )

    with pytest.raises(ACLSecurityError, match="Unexpected inheritance flags"):
        manager._validate_allowed_rules(
            invalid_report,
            inherited=False,
            directory=True,
        )


def test_acl_rejects_wrong_propagation_flags(tmp_path, monkeypatch):
    logs_directory = tmp_path / "logs"
    logs_directory.mkdir()

    manager = make_manager(monkeypatch, logs_directory)
    report = make_valid_report(manager)

    rules = list(report.rules)
    original = rules[0]

    rules[0] = ACLRule(
        sid=original.sid,
        rights=original.rights,
        access_type=original.access_type,
        is_inherited=original.is_inherited,
        inheritance_flags=original.inheritance_flags,
        propagation_flags="InheritOnly",
    )

    invalid_report = ACLReport(
        path=report.path,
        inheritance_protected=True,
        rules=tuple(rules),
    )

    with pytest.raises(ACLSecurityError, match="Unexpected propagation flags"):
        manager._validate_allowed_rules(
            invalid_report,
            inherited=False,
            directory=True,
        )


def test_acl_rejects_wrong_rule_count(tmp_path, monkeypatch):
    logs_directory = tmp_path / "logs"
    logs_directory.mkdir()

    manager = make_manager(monkeypatch, logs_directory)
    report = make_valid_report(manager)

    invalid_report = ACLReport(
        path=report.path,
        inheritance_protected=True,
        rules=report.rules[:-1],
    )

    with pytest.raises(ACLSecurityError, match="Unexpected ACL rule count"):
        manager._validate_allowed_rules(
            invalid_report,
            inherited=False,
            directory=True,
        )
