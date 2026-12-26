import pytest

from aether.security import (
    ToolPermission,
    ToolPermissionPolicy,
)
from aether.tools.base import ToolDefinition, ToolResult
from aether.tools.executor import ToolExecutor
from aether.tools.protocol import (
    ToolCall,
    ToolCallStatus,
)
from aether.tools.registry import ToolRegistry
from aether.tools.tool_controller import ToolController


def create_controller(
    permission,
    approval_handler=None,
):
    registry = ToolRegistry()
    execution_count = {"value": 0}

    def handler(arguments):
        execution_count["value"] += 1
        return ToolResult(
            success=True,
            output="executed",
        )

    registry.register(
        ToolDefinition(
            name="test_tool",
            description="Test tool.",
            parameters={
                "type": "object",
                "properties": {},
                "required": [],
                "additionalProperties": False,
            },
            handler=handler,
        )
    )

    executor = ToolExecutor(registry)

    policy = ToolPermissionPolicy(
        tool_permissions={
            "test_tool": permission,
        }
    )

    controller = ToolController(
        registry=registry,
        executor=executor,
        permission_policy=policy,
        approval_handler=approval_handler,
    )

    return controller, executor, execution_count


@pytest.mark.asyncio
async def test_allow_executes_without_approval():
    controller, executor, count = create_controller(
        ToolPermission.ALLOW
    )

    result = await controller.handle_call(
        ToolCall("call_001", "test_tool", {})
    )

    assert result.status == ToolCallStatus.SUCCEEDED
    assert count["value"] == 1
    assert len(executor.audit_log) == 1


@pytest.mark.asyncio
async def test_deny_prevents_execution():
    controller, executor, count = create_controller(
        ToolPermission.DENY
    )

    result = await controller.handle_call(
        ToolCall("call_002", "test_tool", {})
    )

    assert result.status == ToolCallStatus.REJECTED
    assert count["value"] == 0

    records = executor.list_audit_records()
    assert len(records) == 1
    assert records[0].status == "rejected"
    assert records[0].tool_call_id == "call_002"


@pytest.mark.asyncio
async def test_require_approval_without_handler_denies():
    controller, executor, count = create_controller(
        ToolPermission.REQUIRE_APPROVAL
    )

    result = await controller.handle_call(
        ToolCall("call_003", "test_tool", {})
    )

    assert result.status == ToolCallStatus.REJECTED
    assert count["value"] == 0

    records = executor.list_audit_records()
    assert len(records) == 1
    assert records[0].status == "rejected"
    assert records[0].tool_call_id == "call_003"


@pytest.mark.asyncio
async def test_require_approval_approved_executes():
    controller, executor, count = create_controller(
        ToolPermission.REQUIRE_APPROVAL,
        approval_handler=lambda call: True,
    )

    result = await controller.handle_call(
        ToolCall("call_004", "test_tool", {})
    )

    assert result.status == ToolCallStatus.SUCCEEDED
    assert count["value"] == 1
    assert len(executor.audit_log) == 1


@pytest.mark.asyncio
async def test_require_approval_rejected_prevents_execution():
    controller, executor, count = create_controller(
        ToolPermission.REQUIRE_APPROVAL,
        approval_handler=lambda call: False,
    )

    result = await controller.handle_call(
        ToolCall("call_005", "test_tool", {})
    )

    assert result.status == ToolCallStatus.REJECTED
    assert count["value"] == 0

    records = executor.list_audit_records()
    assert len(records) == 1
    assert records[0].status == "rejected"
    assert records[0].tool_call_id == "call_005"


@pytest.mark.asyncio
async def test_async_approval_handler():
    async def approve(call):
        return True

    controller, executor, count = create_controller(
        ToolPermission.REQUIRE_APPROVAL,
        approval_handler=approve,
    )

    result = await controller.handle_call(
        ToolCall("call_006", "test_tool", {})
    )

    assert result.status == ToolCallStatus.SUCCEEDED
    assert count["value"] == 1


@pytest.mark.asyncio
async def test_unknown_tool_is_not_executed():
    controller, executor, count = create_controller(
        ToolPermission.ALLOW
    )

    result = await controller.handle_call(
        ToolCall("call_007", "unknown_tool", {})
    )

    assert result.status == ToolCallStatus.FAILED
    assert count["value"] == 0

    records = executor.list_audit_records()
    assert len(records) == 1
    assert records[0].status == "failed"
    assert records[0].tool_call_id == "call_007"


def test_invalid_permission_policy():
    registry = ToolRegistry()
    executor = ToolExecutor(registry)

    with pytest.raises(TypeError):
        ToolController(
            registry=registry,
            executor=executor,
            permission_policy="allow",
        )