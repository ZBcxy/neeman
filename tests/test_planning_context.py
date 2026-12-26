import json

import pytest

from aether.config.secrets import SecretManager
from aether.config.settings import RuntimeSettings, Settings
from aether.core.runtime import AgentRuntime
from aether.planning.models import PlanStepStatus
from aether.tools.protocol import AssistantTurn
from aether.tools.registry import ToolRegistry


class StepContextModel:
    provider = "openai"

    def __init__(self):
        self.reviews = [
            json.dumps({"complete": True, "reason": "First step verified."}),
            json.dumps({"complete": True, "reason": "Second step verified."}),
            json.dumps({"complete": True, "reason": "Overall goal verified."}),
        ]
        self.execution_prompts = []
        self.outputs = ["first output", "second output"]

    async def generate(self, messages, max_tokens=None):
        return self.reviews.pop(0)

    async def generate_turn(self, messages, tools):
        self.execution_prompts.append(messages[-1]["content"])
        return AssistantTurn(content=self.outputs.pop(0))

    def get_model_info(self):
        return {"provider": self.provider, "model": "step-context"}

    async def close(self):
        return None


@pytest.mark.asyncio
async def test_later_plan_steps_receive_verified_results_from_prior_steps():
    model = StepContextModel()
    plan = json.dumps({
        "steps": [
            {
                "id": "step_1",
                "description": "Inspect the source and identify the value.",
                "depends_on": [],
            },
            {
                "id": "step_2",
                "description": "Use the identified value to produce the final output.",
                "depends_on": ["step_1"],
            },
        ]
    })
    model.reviews.insert(0, plan)
    runtime = AgentRuntime(
        model_gateway=model,
        tool_registry=ToolRegistry(),
        register_builtins=False,
        settings=Settings(
            runtime=RuntimeSettings(
                planning_enabled=True,
                max_plan_steps=4,
                max_replans=1,
                max_step_attempts=1,
            )
        ),
        secret_manager=SecretManager(env_file=None),
    )

    task = await runtime.create_task("Inspect the source and produce an output.")
    completed = await runtime.run_task(task.task_id)

    assert completed.plan.steps[0].status == PlanStepStatus.COMPLETED
    assert completed.plan.steps[1].status == PlanStepStatus.COMPLETED
    assert "first output" in model.execution_prompts[1]
