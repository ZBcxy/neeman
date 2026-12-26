import json

import pytest

from aether.config.secrets import SecretManager
from aether.config.settings import RuntimeSettings, Settings
from aether.core.runtime import AgentRuntime
from aether.core.task import AgentTask, TaskStatus
from aether.core.task_storage import TaskStorage
from aether.planning.models import (
    ExecutionPlan,
    PlanStatus,
    PlanStep,
    PlanStepStatus,
)
from aether.tools.protocol import AssistantTurn
from aether.tools.registry import ToolRegistry


class ResumeModel:
    provider = "openai"

    def __init__(self):
        self.validation_responses = [
            json.dumps({"complete": True, "reason": "Second step verified."}),
            json.dumps({"complete": True, "reason": "The overall goal is satisfied."}),
        ]

    async def generate(self, messages, max_tokens=None):
        return self.validation_responses.pop(0)

    async def generate_turn(self, messages, tools):
        return AssistantTurn(content="step output")

    def get_model_info(self):
        return {"provider": self.provider, "model": "resume-test"}

    async def close(self):
        return None


@pytest.mark.asyncio
async def test_resumed_task_keeps_results_from_completed_steps(tmp_path):
    storage = TaskStorage(tmp_path / "resume.db")
    task = AgentTask(
        goal="finish the remaining work",
        status=TaskStatus.PAUSED,
        plan=ExecutionPlan(
            goal="finish the remaining work",
            status=PlanStatus.PAUSED,
            steps=[
                PlanStep(
                    "first step",
                    step_id="step_1",
                    status=PlanStepStatus.COMPLETED,
                    result="first result",
                ),
                PlanStep(
                    "second step",
                    step_id="step_2",
                    depends_on=["step_1"],
                ),
            ],
        ),
    )
    storage.save(task)
    runtime = AgentRuntime(
        model_gateway=ResumeModel(),
        tool_registry=ToolRegistry(),
        register_builtins=False,
        settings=Settings(
            runtime=RuntimeSettings(
                planning_enabled=True,
                max_plan_steps=8,
                max_replans=2,
                max_step_attempts=2,
            )
        ),
        secret_manager=SecretManager(env_file=None),
        task_storage=storage,
    )
    runtime.load_task(task.task_id)

    completed = await runtime.run_task(task.task_id)

    assert completed.status == TaskStatus.COMPLETED
    assert completed.result == "first result\nstep output"
    storage.close()
