import json

import pytest

from aether.config.secrets import SecretManager
from aether.config.settings import RuntimeSettings, Settings
from aether.core.runtime import AgentRuntime, TaskInterruptionError
from aether.core.task import TaskStatus
from aether.core.task_storage import TaskStorage
from aether.planning.models import PlanStepStatus
from aether.tools.base import ToolDefinition, ToolResult
from aether.tools.protocol import AssistantTurn, ToolCall
from aether.tools.registry import ToolRegistry


class FailingAfterToolModel:
    provider = "openai"

    def __init__(self):
        self.turn = 0

    async def generate(self, messages, max_tokens=None):
        return json.dumps({
            "steps": [{
                "id": "step_1",
                "description": "Perform the side effect and report it.",
                "depends_on": [],
            }]
        })

    async def generate_turn(self, messages, tools):
        self.turn += 1
        if self.turn == 1:
            return AssistantTurn(
                tool_calls=[
                    ToolCall(
                        call_id="side-effect-call",
                        name="side_effect",
                        arguments={},
                    )
                ],
                finish_reason="tool_calls",
            )
        raise RuntimeError("synthetic failure after tool execution")

    def get_model_info(self):
        return {"provider": self.provider, "model": "failure-test"}

    async def close(self):
        return None


@pytest.mark.asyncio
async def test_runtime_pauses_for_reconciliation_after_tool_side_effect(tmp_path):
    effects = []
    registry = ToolRegistry()
    registry.register(
        ToolDefinition(
            name="side_effect",
            description="Record a synthetic side effect.",
            parameters={"type": "object", "properties": {}, "additionalProperties": False},
            handler=lambda _args: (
                effects.append("executed")
                or ToolResult(success=True, output="effect recorded")
            ),
        )
    )
    storage = TaskStorage(tmp_path / "tasks.db")
    runtime = AgentRuntime(
        model_gateway=FailingAfterToolModel(),
        tool_registry=registry,
        register_builtins=False,
        approval_handler=lambda _call: True,
        settings=Settings(
            runtime=RuntimeSettings(
                planning_enabled=True,
                max_plan_steps=4,
                max_replans=1,
                max_step_attempts=1,
            )
        ),
        secret_manager=SecretManager(env_file=None),
        task_storage=storage,
    )
    task = await runtime.create_task("Perform a side effect.")

    with pytest.raises(TaskInterruptionError, match="Reconcile"):
        await runtime.run_task(task.task_id)

    assert effects == ["executed"]
    assert task.status == TaskStatus.PAUSED
    assert task.plan.steps[0].status == PlanStepStatus.INTERRUPTED
    assert "effect recorded" in json.dumps(task.plan.steps[0].evidence)
    persisted = storage.get(task.task_id)
    assert persisted.status == TaskStatus.PAUSED
    assert persisted.plan.steps[0].status == PlanStepStatus.INTERRUPTED
    storage.close()
