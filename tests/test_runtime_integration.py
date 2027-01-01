import asyncio

from neeman.config.secrets import SecretManager
from neeman.core.runtime import AgentRuntime
from neeman.core.task import TaskStatus, AgentTask
from neeman.core.task_storage import TaskStorage
from neeman.security import ToolPermission, ToolPermissionPolicy
from neeman.tools.base import ToolDefinition, ToolResult
from neeman.tools.protocol import AssistantTurn, ToolCall
from neeman.tools.registry import ToolRegistry


class FakeModel:
    """模拟模型：先调用工具，再根据工具结果返回答案。"""

    def __init__(self):
        self.calls = 0

    async def generate_turn(self, messages, tools):
        self.calls += 1

        if self.calls == 1:
            return AssistantTurn(
                content="我来计算。",
                tool_calls=[
                    ToolCall(
                        call_id="call_001",
                        name="test_calculator",
                        arguments={"a": 2, "b": 3},
                    )
                ],
                finish_reason="tool_calls",
            )

        assert any(
            message.role == "tool"
            and "5" in str(message.content)
            for message in messages
        )

        return AssistantTurn(
            content="计算结果是 5。",
            finish_reason="stop",
        )


class FailingModel:
    async def generate_turn(self, messages, tools):
        raise RuntimeError("simulated model failure")


def make_runtime(
    model,
    task_storage=None,
    permission_policy=None,
    approval_handler=None,
    execution_counter=None,
):
    registry = ToolRegistry()

    def calculate(args):
        if execution_counter is not None:
            execution_counter.append(args)

        return ToolResult(
            success=True,
            output=str(args["a"] + args["b"]),
        )

    registry.register(
        ToolDefinition(
            name="test_calculator",
            description="仅用于集成测试的加法工具",
            parameters={
                "type": "object",
                "properties": {
                    "a": {"type": "integer"},
                    "b": {"type": "integer"},
                },
                "required": ["a", "b"],
                "additionalProperties": False,
            },
            handler=calculate,
            risk_level="low",
            declared_permission="allow",
        )
    )

    return AgentRuntime(
        model_gateway=model,
        tool_registry=registry,
        task_storage=task_storage,
        secret_manager=SecretManager(env_file=None),
        permission_policy=(
            permission_policy
            or ToolPermissionPolicy(
                default_permission=ToolPermission.ALLOW
            )
        ),
        approval_handler=approval_handler,
        register_builtins=False,
    )


def test_runtime_executes_tool_and_returns_final_answer():
    async def run():
        runtime = make_runtime(FakeModel())

        try:
            task = await runtime.create_task("计算 2 + 3")
            result = await runtime.run_task(task.task_id)

            assert result.status == TaskStatus.COMPLETED
            assert "5" in result.result
            assert any(
                item.get("name") == "test_calculator"
                and item.get("success") is True
                for item in result.observations
            )
        finally:
            await runtime.close()

    asyncio.run(run())


def test_runtime_marks_task_failed_when_model_raises():
    async def run():
        runtime = make_runtime(FailingModel())

        try:
            task = await runtime.create_task("触发模拟模型异常")

            try:
                await runtime.run_task(task.task_id)
            except RuntimeError as exc:
                assert "simulated model failure" in str(exc)
            else:
                raise AssertionError("Expected model failure")

            assert task.status == TaskStatus.FAILED
            assert "simulated model failure" in task.error
        finally:
            await runtime.close()

    asyncio.run(run())


def test_task_storage_persists_and_restores_task(tmp_path):
    db_path = tmp_path / "integration.db"
    storage = TaskStorage(db_path, require_encryption=False)

    try:
        task = AgentTask(goal="SQLite integration test")
        task.result = "persisted result"
        task.set_status(TaskStatus.COMPLETED)

        storage.save(task)

        restored = storage.get(task.task_id)

        assert restored is not None
        assert restored.task_id == task.task_id
        assert restored.goal == task.goal
        assert restored.result == "persisted result"
        assert restored.status == TaskStatus.COMPLETED
    finally:
        storage.close()


def test_task_lease_prevents_concurrent_runtime_ownership(tmp_path):
    db_path = tmp_path / "lease.db"
    storage = TaskStorage(db_path, require_encryption=False)

    try:
        task = AgentTask(goal="Lease integration test")
        storage.save(task)

        assert storage.claim_lease(
            task.task_id,
            "runtime-owner-1",
            ttl_seconds=300,
        )

        assert not storage.claim_lease(
            task.task_id,
            "runtime-owner-2",
            ttl_seconds=300,
        )

        assert storage.release_lease(
            task.task_id,
            "runtime-owner-1",
        )

        assert storage.claim_lease(
            task.task_id,
            "runtime-owner-2",
            ttl_seconds=300,
        )
    finally:
        storage.close()


def test_runtime_denied_tool_never_executes():
    async def run():
        executions = []

        runtime = make_runtime(
            FakeModel(),
            permission_policy=ToolPermissionPolicy(
                default_permission=ToolPermission.DENY
            ),
            execution_counter=executions,
        )

        try:
            result = await runtime.tool_controller.handle_call(
                ToolCall(
                    call_id="deny_001",
                    name="test_calculator",
                    arguments={"a": 2, "b": 3},
                )
            )

            assert result.status.value == "rejected"
            assert executions == []
            assert "denied" in result.error.lower()
        finally:
            await runtime.close()

    asyncio.run(run())


def test_runtime_rejected_approval_never_executes():
    async def run():
        executions = []
        approval_calls = []

        def reject_approval(call):
            approval_calls.append(call.name)
            return False

        runtime = make_runtime(
            FakeModel(),
            permission_policy=ToolPermissionPolicy(
                default_permission=ToolPermission.REQUIRE_APPROVAL
            ),
            approval_handler=reject_approval,
            execution_counter=executions,
        )

        try:
            result = await runtime.tool_controller.handle_call(
                ToolCall(
                    call_id="approval_reject_001",
                    name="test_calculator",
                    arguments={"a": 2, "b": 3},
                )
            )

            assert result.status.value == "rejected"
            assert len(approval_calls) == 1
            assert executions == []
            assert "not approved" in result.error.lower()
        finally:
            await runtime.close()

    asyncio.run(run())


def test_runtime_approved_tool_executes():
    async def run():
        executions = []
        approval_calls = []
        approval_decision = {"approved": False}

        def approval_handler(call):
            approval_calls.append(call.name)
            return approval_decision["approved"]

        runtime = make_runtime(
            FakeModel(),
            permission_policy=ToolPermissionPolicy(
                default_permission=ToolPermission.REQUIRE_APPROVAL
            ),
            approval_handler=approval_handler,
            execution_counter=executions,
        )

        try:
            call = ToolCall(
                call_id="approval_allow_001",
                name="test_calculator",
                arguments={"a": 2, "b": 3},
            )

            # 第一次拒绝：工具不应该执行。
            rejected = await runtime.tool_controller.handle_call(call)

            assert rejected.status.value == "rejected"
            assert executions == []

            # 用户批准后，再次调用工具。
            approval_decision["approved"] = True

            approved = await runtime.tool_controller.handle_call(
                ToolCall(
                    call_id="approval_allow_002",
                    name="test_calculator",
                    arguments={"a": 2, "b": 3},
                )
            )

            assert approved.status.value == "succeeded"
            assert approved.output == "5"
            assert len(approval_calls) == 2
            assert len(executions) == 1
            assert executions[0] == {"a": 2, "b": 3}
        finally:
            await runtime.close()

    asyncio.run(run())
