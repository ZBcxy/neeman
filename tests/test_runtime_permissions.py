import pytest

from aether.config.settings import SecuritySettings, Settings
from aether.core.runtime import AgentRuntime
from aether.tools.base import ToolDefinition, ToolResult
from aether.tools.protocol import AssistantTurn, ToolCall
from aether.tools.registry import ToolRegistry
from aether.tools.executor import ToolExecutor
from aether.tools.tool_controller import ToolController


pytestmark = pytest.mark.asyncio


class FakeModel:
    provider = "openai"

    def __init__(self, tool_name="side_effect"):
        self.calls = 0
        self.tool_name = tool_name
        self.messages = []

    async def generate_turn(self, messages, tools):
        self.messages.append(messages)
        self.calls += 1
        if self.calls == 1:
            return AssistantTurn(
                tool_calls=[
                    ToolCall(
                        call_id="call-1",
                        name=self.tool_name,
                        arguments={"value": "payload"},
                    )
                ],
                finish_reason="tool_calls",
            )
        return AssistantTurn(content="finished")

    def get_model_info(self):
        return {"provider": self.provider, "model": "fake"}

    async def close(self):
        pass


def make_runtime(settings=None, approval_handler=None, handler=None):
    side_effects = []
    registry = ToolRegistry()

    def execute(arguments):
        side_effects.append(arguments["value"])
        return ToolResult(success=True, output="executed")

    registry.register(
        ToolDefinition(
            name="side_effect",
            description="A test tool with a visible side effect.",
            parameters={
                "type": "object",
                "properties": {"value": {"type": "string"}},
                "required": ["value"],
                "additionalProperties": False,
            },
            handler=handler or execute,
        )
    )
    model = FakeModel()
    runtime = AgentRuntime(
        model_gateway=model,
        tool_registry=registry,
        settings=settings or Settings(),
        approval_handler=approval_handler,
    )
    return runtime, side_effects


async def run_once(runtime):
    task = await runtime.create_task("Perform the test operation")
    await runtime.run_task(task.task_id)
    return task


async def test_default_policy_requires_approval_and_fails_closed():
    runtime, side_effects = make_runtime()
    try:
        await run_once(runtime)
        assert side_effects == []
        assert len(runtime.tool_executor.audit_log) == 1
        assert runtime.tool_executor.audit_log[0].status == "rejected"
        tool_result_message = runtime.model.messages[1][-1]
        assert '"status": "rejected"' in tool_result_message["content"]
    finally:
        await runtime.close()


async def test_explicit_deny_never_executes_tool():
    settings = Settings(
        security=SecuritySettings(default_tool_permission="deny")
    )
    runtime, side_effects = make_runtime(settings=settings)
    try:
        await run_once(runtime)
        assert side_effects == []
        assert len(runtime.tool_executor.audit_log) == 1
        assert runtime.tool_executor.audit_log[0].status == "rejected"
    finally:
        await runtime.close()


async def test_explicit_allow_executes_tool_without_approval():
    settings = Settings(
        security=SecuritySettings(default_tool_permission="allow")
    )
    runtime, side_effects = make_runtime(settings=settings)
    try:
        await run_once(runtime)
        assert side_effects == ["payload"]
        assert runtime.tool_executor.audit_log[0].status == "succeeded"
    finally:
        await runtime.close()


async def test_approval_required_tool_is_rejected_without_handler():
    settings = Settings(
        security=SecuritySettings(
            default_tool_permission="allow",
            approval_required_tools=["side_effect"],
        )
    )
    runtime, side_effects = make_runtime(settings=settings)
    try:
        await run_once(runtime)
        assert side_effects == []
    finally:
        await runtime.close()


async def test_approval_handler_can_approve_or_reject():
    settings = Settings(
        security=SecuritySettings(default_tool_permission="require_approval")
    )

    rejected_runtime, rejected_effects = make_runtime(
        settings=settings,
        approval_handler=lambda call: False,
    )
    try:
        await run_once(rejected_runtime)
        assert rejected_effects == []
    finally:
        await rejected_runtime.close()

    approved_runtime, approved_effects = make_runtime(
        settings=settings,
        approval_handler=lambda call: True,
    )
    try:
        await run_once(approved_runtime)
        assert approved_effects == ["payload"]
    finally:
        await approved_runtime.close()


async def test_runtime_uses_configured_max_tool_rounds():
    settings = Settings()
    settings.runtime.max_tool_rounds = 3
    runtime, _ = make_runtime(settings=settings)
    try:
        assert runtime.max_tool_rounds == 3
    finally:
        await runtime.close()



async def test_injected_controller_cannot_bypass_runtime_default_policy():
    side_effects = []
    registry = ToolRegistry()

    def execute(arguments):
        side_effects.append(arguments["value"])
        return ToolResult(success=True, output="executed")

    registry.register(
        ToolDefinition(
            name="side_effect",
            description="A test tool with a visible side effect.",
            parameters={
                "type": "object",
                "properties": {"value": {"type": "string"}},
                "required": ["value"],
                "additionalProperties": False,
            },
            handler=execute,
        )
    )
    executor = ToolExecutor(registry)
    controller = ToolController(registry=registry, executor=executor)
    runtime = AgentRuntime(
        model_gateway=FakeModel(),
        tool_registry=registry,
        tool_executor=executor,
        tool_controller=controller,
    )
    try:
        await run_once(runtime)
        assert side_effects == []
        assert controller.permission_policy is not None
    finally:
        await runtime.close()
