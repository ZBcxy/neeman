
import pytest

from aether.tools.protocol import (
    AssistantTurn,
    ToolCall,
    ToolCallResult,
    ToolCallStatus,
)


def test_tool_call_creation():
    call = ToolCall(
        call_id="call_001",
        name="calculator",
        arguments={
            "a": 10,
            "b": 5,
            "operation": "add",
        },
    )

    assert call.call_id == "call_001"
    assert call.name == "calculator"
    assert call.arguments["a"] == 10


def test_tool_call_rejects_empty_id():
    with pytest.raises(ValueError):
        ToolCall(
            call_id="",
            name="calculator",
        )


def test_tool_call_rejects_empty_name():
    with pytest.raises(ValueError):
        ToolCall(
            call_id="call_001",
            name="",
        )


def test_tool_call_rejects_non_dictionary_arguments():
    with pytest.raises(TypeError):
        ToolCall(
            call_id="call_001",
            name="calculator",
            arguments="invalid",
        )


def test_tool_call_to_dict():
    call = ToolCall(
        call_id="call_002",
        name="get_current_time",
    )

    data = call.to_dict()

    assert data == {
        "call_id": "call_002",
        "name": "get_current_time",
        "arguments": {},
    }


def test_tool_call_from_dict():
    call = ToolCall.from_dict({
        "call_id": "call_003",
        "name": "calculator",
        "arguments": {"a": 1, "b": 2, "operation": "add"},
    })

    assert call.call_id == "call_003"
    assert call.arguments["b"] == 2


def test_tool_call_from_dict_rejects_invalid_input():
    with pytest.raises(TypeError):
        ToolCall.from_dict("invalid")


def test_successful_tool_call_result():
    result = ToolCallResult(
        call_id="call_004",
        name="calculator",
        status=ToolCallStatus.SUCCEEDED,
        output=15,
    )

    assert result.success is True
    assert result.output == 15
    assert result.error is None


def test_failed_tool_call_result():
    result = ToolCallResult(
        call_id="call_005",
        name="calculator",
        status=ToolCallStatus.FAILED,
        error="Division by zero",
    )

    assert result.success is False
    assert result.error == "Division by zero"


def test_tool_call_result_accepts_status_string():
    result = ToolCallResult(
        call_id="call_006",
        name="calculator",
        status="succeeded",
        output=10,
    )

    assert result.status == ToolCallStatus.SUCCEEDED


def test_tool_call_result_rejects_success_with_error():
    with pytest.raises(ValueError):
        ToolCallResult(
            call_id="call_007",
            name="calculator",
            status=ToolCallStatus.SUCCEEDED,
            error="Unexpected error",
        )


def test_tool_call_result_requires_error_for_failure():
    with pytest.raises(ValueError):
        ToolCallResult(
            call_id="call_008",
            name="calculator",
            status=ToolCallStatus.FAILED,
        )


def test_tool_call_result_to_dict():
    result = ToolCallResult(
        call_id="call_009",
        name="calculator",
        status=ToolCallStatus.SUCCEEDED,
        output=20,
    )

    data = result.to_dict()

    assert data["call_id"] == "call_009"
    assert data["status"] == "succeeded"
    assert data["success"] is True
    assert data["output"] == 20


def test_tool_call_result_from_dict():
    result = ToolCallResult.from_dict({
        "call_id": "call_010",
        "name": "calculator",
        "status": "failed",
        "output": None,
        "error": "Invalid input",
    })

    assert result.status == ToolCallStatus.FAILED
    assert result.error == "Invalid input"


def test_assistant_turn_with_tool_calls():
    turn = AssistantTurn(
        content="I will calculate this.",
        tool_calls=[
            ToolCall(
                call_id="call_011",
                name="calculator",
                arguments={
                    "a": 10,
                    "b": 20,
                    "operation": "add",
                },
            )
        ],
        finish_reason="tool_calls",
    )

    assert turn.has_tool_calls is True
    assert len(turn.tool_calls) == 1
    assert turn.finish_reason == "tool_calls"


def test_assistant_turn_without_tool_calls():
    turn = AssistantTurn(
        content="The answer is 42.",
    )

    assert turn.has_tool_calls is False
    assert turn.content == "The answer is 42."


def test_assistant_turn_to_dict_and_back():
    original = AssistantTurn(
        content="Let me check.",
        tool_calls=[
            ToolCall(
                call_id="call_012",
                name="get_current_time",
            )
        ],
        finish_reason="tool_calls",
    )

    restored = AssistantTurn.from_dict(original.to_dict())

    assert restored.content == original.content
    assert restored.finish_reason == original.finish_reason
    assert restored.tool_calls[0].call_id == "call_012"


def test_assistant_turn_rejects_invalid_tool_call():
    with pytest.raises(TypeError):
        AssistantTurn(tool_calls=["invalid"])
