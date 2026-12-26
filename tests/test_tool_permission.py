
import pytest

from aether.security import (
    PermissionDecision,
    ToolPermission,
    ToolPermissionPolicy,
)


def test_default_permission_requires_approval():
    policy = ToolPermissionPolicy()

    decision = policy.check("calculator")

    assert decision.permission == ToolPermission.REQUIRE_APPROVAL
    assert decision.allowed is True
    assert decision.requires_approval is True


def test_unknown_tool_requires_approval_by_default():
    policy = ToolPermissionPolicy()

    decision = policy.check("unknown_tool")

    assert decision.permission == ToolPermission.REQUIRE_APPROVAL
    assert decision.allowed is True
    assert decision.requires_approval is True


def test_explicit_allow_permission():
    policy = ToolPermissionPolicy(
        tool_permissions={
            "calculator": ToolPermission.ALLOW,
        }
    )

    decision = policy.check("calculator")

    assert decision.permission == ToolPermission.ALLOW
    assert decision.allowed is True
    assert decision.requires_approval is False


def test_explicit_deny_permission():
    policy = ToolPermissionPolicy(
        tool_permissions={
            "dangerous_tool": ToolPermission.DENY,
        }
    )

    decision = policy.check("dangerous_tool")

    assert decision.permission == ToolPermission.DENY
    assert decision.allowed is False
    assert decision.requires_approval is False


def test_custom_default_permission():
    policy = ToolPermissionPolicy(
        default_permission=ToolPermission.DENY
    )

    decision = policy.check("unknown_tool")

    assert decision.permission == ToolPermission.DENY
    assert decision.allowed is False


def test_custom_permission_overrides_default():
    policy = ToolPermissionPolicy(
        default_permission=ToolPermission.DENY,
        tool_permissions={
            "calculator": ToolPermission.ALLOW,
        }
    )

    assert policy.check("calculator").allowed is True
    assert policy.check("unknown_tool").allowed is False


def test_set_permission():
    policy = ToolPermissionPolicy(
        default_permission=ToolPermission.DENY
    )

    policy.set_permission(
        "calculator",
        ToolPermission.ALLOW,
    )

    assert policy.check("calculator").allowed is True


def test_update_permission():
    policy = ToolPermissionPolicy(
        tool_permissions={
            "calculator": ToolPermission.ALLOW,
        }
    )

    policy.set_permission(
        "calculator",
        ToolPermission.DENY,
    )

    assert policy.check("calculator").allowed is False


def test_remove_permission():
    policy = ToolPermissionPolicy(
        default_permission=ToolPermission.DENY,
        tool_permissions={
            "calculator": ToolPermission.ALLOW,
        }
    )

    removed = policy.remove_permission("calculator")

    assert removed is True
    assert policy.check("calculator").permission == ToolPermission.DENY


def test_remove_nonexistent_permission():
    policy = ToolPermissionPolicy()

    assert policy.remove_permission("unknown") is False


def test_list_permissions():
    policy = ToolPermissionPolicy(
        tool_permissions={
            "calculator": ToolPermission.ALLOW,
            "dangerous_tool": ToolPermission.DENY,
        }
    )

    permissions = policy.list_permissions()

    assert permissions == {
        "calculator": "allow",
        "dangerous_tool": "deny",
    }


def test_permission_decision_to_dict():
    decision = PermissionDecision(
        tool_name="calculator",
        permission=ToolPermission.ALLOW,
        allowed=True,
        requires_approval=False,
        reason="Allowed.",
    )

    assert decision.to_dict() == {
        "tool_name": "calculator",
        "permission": "allow",
        "allowed": True,
        "requires_approval": False,
        "reason": "Allowed.",
    }


def test_invalid_default_permission():
    with pytest.raises(TypeError):
        ToolPermissionPolicy(default_permission="allow")


def test_invalid_permission_mapping():
    with pytest.raises(TypeError):
        ToolPermissionPolicy(
            tool_permissions={
                "calculator": "allow",
            }
        )


def test_invalid_tool_name():
    policy = ToolPermissionPolicy()

    with pytest.raises(ValueError):
        policy.check(" ")

    with pytest.raises(ValueError):
        policy.set_permission("", ToolPermission.ALLOW)

    with pytest.raises(ValueError):
        policy.remove_permission(" ")


def test_invalid_permission_value():
    policy = ToolPermissionPolicy()

    with pytest.raises(TypeError):
        policy.set_permission("calculator", "allow")


def test_permission_mapping_is_copied():
    permissions = {
        "calculator": ToolPermission.ALLOW,
    }

    policy = ToolPermissionPolicy(
        tool_permissions=permissions
    )

    permissions["calculator"] = ToolPermission.DENY

    assert policy.check("calculator").permission == ToolPermission.ALLOW
