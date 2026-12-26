import pytest

from aether.tools.base import ToolDefinition, ToolResult
from aether.tools.executor import ToolExecutor
from aether.tools.protocol import (
    AssistantTurn,
    ToolCall,
    ToolCallResult,
    ToolCallStatus,
)
from aether.tools.registry import ToolRegistry
from aether.tools.tool_controller import ToolController
from aether.security import ToolPermission, ToolPermissionPolicy


def create_registry():
    registry = ToolRegistry()

    registry.register(
        ToolDefinition(
            name="calculator",
            description="Perform calculations.",
            parameters={
                "type": "object",
                "properties": {
                    "a": {"type": "number"},
                    "b": {"type": "number"},
                },
                "required": ["a", "b"],
                "additionalProperties": False,
            },
            handler=lambda arguments: ToolResult(
                success=True,
                output=arguments["a"] + arguments["b"],
            ),
        )
    )

    registry.register(
        ToolDefinition(
            name="dangerous_tool",
            description="A tool requiring approval.",
            parameters={
                "type": "object",
                "properties": {},
                "required": [],
                "additionalProperties": False,
            },
            handler=lambda arguments: ToolResult(
                success=True,
                output="executed",
            ),
        )
    )

    registry.register(
        ToolDefinition(
            name="failing_tool",
            description="A tool that fails.",
            parameters={
                "type": "object",
                "properties": {},
                "required": [],
                "additionalProperties": False,
            },
            handler=lambda arguments: ToolResult(
                success=False,
                error="Expected failure",
            ),
        )
    )

    return registry


def create_controller(
    approval_required_tools=None,
    approval_handler=None,
):
    registry = create_registry()
    executor = ToolExecutor(registry)

    tool_permissions = {
        name: ToolPermission.REQUIRE_APPROVAL
        for name in (approval_required_tools or set())
    }

    permission_policy = ToolPermissionPolicy(
        default_permission=ToolPermission.ALLOW,
        tool_permissions=tool_permissions,
    )

    controller = ToolController(
        registry=registry,
        executor=executor,
        approval_required_tools=approval_required_tools,
        approval_handler=approval_handler,
        permission_policy=permission_policy,
    )

    return controller, executor


@pytest.mark.asyncio
async def test_successful_tool_call():
    controller, executor = create_controller()

    result = await controller.handle_call(
        ToolCall(
            call_id="call_001",
            name="calculator",
            arguments={"a": 10, "b": 20},
        )
    )

    assert isinstance(result, ToolCallResult)
    assert result.call_id == "call_001"
    assert result.name == "calculator"
    assert result.status == ToolCallStatus.SUCCEEDED
    assert result.output == 30
    assert len(executor.list_audit_records()) == 1


@pytest.mark.asyncio
async def test_unknown_tool_is_rejected():
    controller, executor = create_controller()

    result = await controller.handle_call(
        ToolCall(
            call_id="call_002",
            name="unknown_tool",
        )
    )

    assert result.status == ToolCallStatus.FAILED
    assert "Tool not found" in result.error

    records = executor.list_audit_records()
    assert len(records) == 1
    assert records[0].status == "failed"
    assert records[0].tool_call_id == "call_002"


@pytest.mark.asyncio
async def test_failed_tool_execution():
    controller, executor = create_controller()

    result = await controller.handle_call(
        ToolCall(
            call_id="call_003",
            name="failing_tool",
        )
    )

    assert result.status == ToolCallStatus.FAILED
    assert result.error == "Expected failure"
    assert len(executor.list_audit_records()) == 1


@pytest.mark.asyncio
async def test_invalid_arguments_do_not_execute_handler():
    controller, executor = create_controller()

    result = await controller.handle_call(
        ToolCall(
            call_id="call_004",
            name="calculator",
            arguments={"a": 10},
        )
    )

    assert result.status == ToolCallStatus.FAILED
    assert "Missing required argument" in result.error
    assert len(executor.list_audit_records()) == 1


@pytest.mark.asyncio
async def test_approval_required_without_handler_is_rejected():
    controller, executor = create_controller(
        approval_required_tools={"dangerous_tool"},
    )

    result = await controller.handle_call(
        ToolCall(
            call_id="call_005",
            name="dangerous_tool",
        )
    )

    assert result.status == ToolCallStatus.REJECTED

    records = executor.list_audit_records()
    assert len(records) == 1
    assert records[0].status == "rejected"
    assert records[0].tool_call_id == "call_005"


@pytest.mark.asyncio
async def test_approval_denied_prevents_execution():
    approval_calls = []

    async def approval_handler(call):
        approval_calls.append(call.call_id)
        return False

    controller, executor = create_controller(
        approval_required_tools={"dangerous_tool"},
        approval_handler=approval_handler,
    )

    result = await controller.handle_call(
        ToolCall(
            call_id="call_006",
            name="dangerous_tool",
        )
    )

    assert result.status == ToolCallStatus.REJECTED
    assert approval_calls == ["call_006"]

    records = executor.list_audit_records()
    assert len(records) == 1
    assert records[0].status == "rejected"
    assert records[0].tool_call_id == "call_006"


@pytest.mark.asyncio
async def test_approval_granted_allows_execution():
    async def approval_handler(call):
        return True

    controller, executor = create_controller(
        approval_required_tools={"dangerous_tool"},
        approval_handler=approval_handler,
    )

    result = await controller.handle_call(
        ToolCall(
            call_id="call_007",
            name="dangerous_tool",
        )
    )

    assert result.status == ToolCallStatus.SUCCEEDED
    assert result.output == "executed"
    assert len(executor.list_audit_records()) == 1


@pytest.mark.asyncio
async def test_approval_handler_must_return_boolean():
    async def approval_handler(call):
        return "yes"

    controller, executor = create_controller(
        approval_required_tools={"dangerous_tool"},
        approval_handler=approval_handler,
    )

    result = await controller.handle_call(
        ToolCall(
            call_id="call_008",
            name="dangerous_tool",
        )
    )

    assert result.status == ToolCallStatus.FAILED
    assert "must return a boolean" in result.error

    records = executor.list_audit_records()
    assert len(records) == 1
    assert records[0].status == "failed"
    assert records[0].tool_call_id == "call_008"


@pytest.mark.asyncio
async def test_handle_turn_processes_multiple_calls():
    controller, executor = create_controller()

    turn = AssistantTurn(
        content="I will perform two calculations.",
        tool_calls=[
            ToolCall(
                call_id="call_009",
                name="calculator",
                arguments={"a": 1, "b": 2},
            ),
            ToolCall(
                call_id="call_010",
                name="calculator",
                arguments={"a": 10, "b": 20},
            ),
        ],
        finish_reason="tool_calls",
    )

    results = await controller.handle_turn(turn)

    assert len(results) == 2
    assert results[0].call_id == "call_009"
    assert results[0].output == 3
    assert results[1].call_id == "call_010"
    assert results[1].output == 30
    assert len(executor.list_audit_records()) == 2


@pytest.mark.asyncio
async def test_handle_turn_continues_after_failed_call():
    controller, executor = create_controller()

    turn = AssistantTurn(
        tool_calls=[
            ToolCall(
                call_id="call_011",
                name="unknown_tool",
            ),
            ToolCall(
                call_id="call_012",
                name="calculator",
                arguments={"a": 2, "b": 3},
            ),
        ],
        finish_reason="tool_calls",
    )

    results = await controller.handle_turn(turn)

    assert results[0].status == ToolCallStatus.FAILED
    assert results[1].status == ToolCallStatus.SUCCEEDED
    assert results[1].output == 5

    records = executor.list_audit_records()
    assert len(records) == 2
    assert records[0].status == "failed"
    assert records[1].status == "succeeded"


@pytest.mark.asyncio
async def test_handle_empty_turn():
    controller, executor = create_controller()

    results = await controller.handle_turn(
        AssistantTurn(content="Hello.")
    )

    assert results == []
    assert executor.list_audit_records() == []


def test_controller_requires_matching_registry():
    registry_a = create_registry()
    registry_b = create_registry()

    executor = ToolExecutor(registry_b)

    with pytest.raises(ValueError, match="same ToolRegistry"):
        ToolController(
            registry=registry_a,
            executor=executor,
        )


def test_approval_required_tools_must_be_a_set():
    registry = create_registry()
    executor = ToolExecutor(registry)

    with pytest.raises(TypeError, match="must be a set"):
        ToolController(
            registry=registry,
            executor=executor,
            approval_required_tools=["dangerous_tool"],
        )


def test_get_approval_required_tools_returns_copy():
    controller, _ = create_controller(
        approval_required_tools={"dangerous_tool"},
    )

    names = controller.get_approval_required_tools()
    names.clear()

    assert controller.get_approval_required_tools() == {
        "dangerous_tool"
    }
