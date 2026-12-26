
import json

import pytest

from aether.core.runtime import AgentRuntime
from aether.core.task import TaskStatus
from aether.config.settings import RuntimeSettings, Settings
from aether.tools.base import ToolDefinition, ToolResult
from aether.tools.protocol import (
    AssistantTurn,
    ToolCall,
    ToolCallStatus,
)
from aether.tools.registry import ToolRegistry


class FakeModelGateway:
    """用于测试 Runtime 的模拟模型网关。"""

    def __init__(self, provider, turns):
        self.provider = provider
        self.turns = list(turns)
        self.calls = []
        self.closed = False

    async def generate_turn(self, messages, tools):
        self.calls.append({
            "messages": json.loads(json.dumps(messages)),
            "tools": tools,
        })

        if not self.turns:
            raise AssertionError("No more fake model turns available.")

        return self.turns.pop(0)

    def get_model_info(self):
        return {"provider": self.provider}

    async def close(self):
        self.closed = True


def create_registry():
    registry = ToolRegistry()

    def add_handler(arguments):
        return ToolResult(
            success=True,
            output=arguments["a"] + arguments["b"],
        )

    registry.register(
        ToolDefinition(
            name="add",
            description="Add two numbers.",
            parameters={
                "type": "object",
                "properties": {
                    "a": {"type": "number"},
                    "b": {"type": "number"},
                },
                "required": ["a", "b"],
                "additionalProperties": False,
            },
            handler=add_handler,
        )
    )

    return registry


def create_runtime(provider, turns, max_tool_rounds=8):
    model = FakeModelGateway(provider, turns)

    runtime = AgentRuntime(
    model_gateway=model,
    tool_registry=create_registry(),
    max_tool_rounds=max_tool_rounds,
    approval_handler=lambda call: True,
)

    return runtime, model


@pytest.mark.asyncio
async def test_runtime_text_only_response():
    runtime, model = create_runtime(
        "openai",
        [
            AssistantTurn(
                content="Hello from Aether.",
            )
        ],
    )

    task = await runtime.create_task("Say hello.")

    result = await runtime.run_task(task.task_id)

    assert result.status == TaskStatus.COMPLETED
    assert result.result == "Hello from Aether."
    assert len(model.calls) == 1


@pytest.mark.asyncio
async def test_runtime_single_tool_call():
    runtime, model = create_runtime(
        "openai",
        [
            AssistantTurn(
                content="I will calculate this.",
                tool_calls=[
                    ToolCall(
                        call_id="call_001",
                        name="add",
                        arguments={"a": 10, "b": 20},
                    )
                ],
                finish_reason="tool_calls",
            ),
            AssistantTurn(
                content="The answer is 30.",
            ),
        ],
    )

    task = await runtime.create_task("Calculate 10 + 20.")

    result = await runtime.run_task(task.task_id)

    assert result.status == TaskStatus.COMPLETED
    assert result.result == "I will calculate this.The answer is 30."
    assert len(model.calls) == 2

    second_messages = model.calls[1]["messages"]

    assert second_messages[-2]["role"] == "assistant"
    assert second_messages[-2]["tool_calls"][0]["id"] == "call_001"

    tool_result = second_messages[-1]

    assert tool_result["role"] == "tool"
    assert tool_result["tool_call_id"] == "call_001"

    result_data = json.loads(tool_result["content"])

    assert result_data["success"] is True
    assert result_data["output"] == 30


@pytest.mark.asyncio
async def test_runtime_multiple_tool_rounds():
    runtime, model = create_runtime(
        "openai",
        [
            AssistantTurn(
                tool_calls=[
                    ToolCall(
                        call_id="call_001",
                        name="add",
                        arguments={"a": 1, "b": 2},
                    )
                ],
                finish_reason="tool_calls",
            ),
            AssistantTurn(
                tool_calls=[
                    ToolCall(
                        call_id="call_002",
                        name="add",
                        arguments={"a": 3, "b": 4},
                    )
                ],
                finish_reason="tool_calls",
            ),
            AssistantTurn(
                content="Both calculations are complete.",
            ),
        ],
    )

    task = await runtime.create_task("Perform two calculations.")

    result = await runtime.run_task(task.task_id)

    assert result.status == TaskStatus.COMPLETED
    assert len(model.calls) == 3

    third_messages = model.calls[2]["messages"]

    tool_results = [
        message
        for message in third_messages
        if message["role"] == "tool"
    ]

    assert len(tool_results) == 2


@pytest.mark.asyncio
async def test_runtime_deepseek_uses_openai_message_format():
    runtime, model = create_runtime(
        "deepseek",
        [
            AssistantTurn(
                tool_calls=[
                    ToolCall(
                        call_id="deepseek_call",
                        name="add",
                        arguments={"a": 5, "b": 6},
                    )
                ],
                finish_reason="tool_calls",
            ),
            AssistantTurn(content="The answer is 11."),
        ],
    )

    task = await runtime.create_task("Calculate 5 + 6.")

    result = await runtime.run_task(task.task_id)

    assert result.status == TaskStatus.COMPLETED

    messages = model.calls[1]["messages"]

    assert messages[-2]["role"] == "assistant"
    assert messages[-1]["role"] == "tool"
    assert messages[-1]["tool_call_id"] == "deepseek_call"


@pytest.mark.asyncio
async def test_runtime_anthropic_message_format():
    runtime, model = create_runtime(
        "anthropic",
        [
            AssistantTurn(
                content="I will calculate.",
                tool_calls=[
                    ToolCall(
                        call_id="anthropic_call",
                        name="add",
                        arguments={"a": 7, "b": 8},
                    )
                ],
                finish_reason="tool_use",
            ),
            AssistantTurn(content="The answer is 15."),
        ],
    )

    task = await runtime.create_task("Calculate 7 + 8.")

    result = await runtime.run_task(task.task_id)

    assert result.status == TaskStatus.COMPLETED

    messages = model.calls[1]["messages"]

    assistant_message = messages[-2]
    tool_result_message = messages[-1]

    assert assistant_message["role"] == "assistant"
    assert assistant_message["content"][0]["type"] == "text"
    assert assistant_message["content"][1]["type"] == "tool_use"

    assert tool_result_message["role"] == "user"
    assert tool_result_message["content"][0]["type"] == "tool_result"
    assert (
        tool_result_message["content"][0]["tool_use_id"]
        == "anthropic_call"
    )


@pytest.mark.asyncio
async def test_runtime_tool_failure_is_returned_to_model():
    runtime, model = create_runtime(
        "openai",
        [
            AssistantTurn(
                tool_calls=[
                    ToolCall(
                        call_id="failed_call",
                        name="add",
                        arguments={"a": "invalid", "b": 2},
                    )
                ],
                finish_reason="tool_calls",
            ),
            AssistantTurn(content="The tool failed, so I cannot calculate it."),
        ],
    )

    task = await runtime.create_task("Calculate an invalid expression.")

    result = await runtime.run_task(task.task_id)

    assert result.status == TaskStatus.COMPLETED

    messages = model.calls[1]["messages"]

    tool_message = messages[-1]
    result_data = json.loads(tool_message["content"])

    assert result_data["success"] is False
    assert result_data["error"] is not None


@pytest.mark.asyncio
async def test_runtime_max_tool_rounds():
    runtime, model = create_runtime(
        "openai",
        [
            AssistantTurn(
                tool_calls=[
                    ToolCall(
                        call_id="call_001",
                        name="add",
                        arguments={"a": 1, "b": 1},
                    )
                ],
                finish_reason="tool_calls",
            ),
            AssistantTurn(
                tool_calls=[
                    ToolCall(
                        call_id="call_002",
                        name="add",
                        arguments={"a": 2, "b": 2},
                    )
                ],
                finish_reason="tool_calls",
            ),
        ],
        max_tool_rounds=1,
    )

    task = await runtime.create_task("Keep calculating.")

    with pytest.raises(
        RuntimeError,
        match="Maximum tool calling rounds exceeded",
    ):
        await runtime.run_task(task.task_id)

    assert task.status == TaskStatus.FAILED
    assert len(model.calls) == 2


@pytest.mark.asyncio
async def test_runtime_model_close():
    runtime, model = create_runtime(
        "openai",
        [
            AssistantTurn(content="Done."),
        ],
    )

    await runtime.close()

    assert model.closed is True


@pytest.mark.asyncio
async def test_runtime_buffers_output_when_streaming_is_disabled():
    model = FakeModelGateway(
        "openai",
        [
            AssistantTurn(
                content="Working. ",
                tool_calls=[
                    ToolCall(
                        call_id="buffered-call",
                        name="add",
                        arguments={"a": 2, "b": 3},
                    )
                ],
                finish_reason="tool_calls",
            ),
            AssistantTurn(content="Done."),
        ],
    )
    runtime = AgentRuntime(
        model_gateway=model,
        tool_registry=create_registry(),
        settings=Settings(runtime=RuntimeSettings(stream=False)),
        approval_handler=lambda _call: True,
    )
    task = await runtime.create_task("Add 2 and 3.")

    chunks = [
        chunk
        async for chunk in runtime.run_task_stream(task.task_id)
    ]

    assert chunks == ["Working. Done."]
