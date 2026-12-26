import json

import pytest

from aether.config.secrets import SecretManager
from aether.config.settings import RuntimeSettings, Settings
from aether.core.runtime import AgentRuntime
from aether.core.task_storage import TaskStorage
from aether.planning.models import PlanStepStatus
from aether.tools.audit import AuditStorage
from aether.tools.base import ToolDefinition, ToolResult
from aether.tools.protocol import AssistantTurn, ToolCall
from aether.tools.registry import ToolRegistry


class EvidenceRuntimeModel:
    provider = "openai"

    def __init__(self):
        self.plan_responses = [
            json.dumps({
                "steps": [{
                    "id": "step_1",
                    "description": "Call the echo tool and report its output.",
                    "depends_on": [],
                }]
            }),
            json.dumps({
                "complete": True,
                "reason": "The observed tool output matches the result.",
            }),
            json.dumps({
                "complete": True,
                "reason": "The overall goal is satisfied.",
            }),
        ]
        self.turns = [
            AssistantTurn(
                tool_calls=[
                    ToolCall(
                        call_id="evidence-call",
                        name="echo",
                        arguments={"value": "evidence value"},
                    )
                ],
                finish_reason="tool_calls",
            ),
            AssistantTurn(content="The echo tool returned evidence value."),
        ]

    async def generate(self, messages, max_tokens=None):
        return self.plan_responses.pop(0)

    async def generate_turn(self, messages, tools):
        return self.turns.pop(0)

    def get_model_info(self):
        return {"provider": self.provider, "model": "evidence-runtime"}

    async def close(self):
        return None


@pytest.mark.asyncio
async def test_runtime_persists_tool_observations_on_plan_step():
    registry = ToolRegistry()
    registry.register(
        ToolDefinition(
            name="echo",
            description="Return the provided value.",
            parameters={
                "type": "object",
                "properties": {"value": {"type": "string"}},
                "required": ["value"],
                "additionalProperties": False,
            },
            handler=lambda args: ToolResult(
                success=True,
                output=args["value"],
            ),
        )
    )
    audit_storage = AuditStorage(":memory:")
    task_storage = TaskStorage(":memory:")
    runtime = AgentRuntime(
        model_gateway=EvidenceRuntimeModel(),
        tool_registry=registry,
        register_builtins=False,
        approval_handler=lambda _call: True,
        audit_storage=audit_storage,
        task_storage=task_storage,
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

    task = await runtime.create_task("Use the echo tool.")
    completed = await runtime.run_task(task.task_id)

    assert completed.plan.steps[0].status == PlanStepStatus.COMPLETED
    assert "evidence value" in json.dumps(
        completed.plan.steps[0].evidence,
        ensure_ascii=False,
    )
    records = audit_storage.list_records(task_id=completed.task_id)
    assert len(records) == 1
    assert records[0].task_id == completed.task_id
    persisted = task_storage.get(completed.task_id)
    assert "evidence value" in json.dumps(
        persisted.plan.steps[0].evidence,
        ensure_ascii=False,
    )
    audit_storage.close()
    task_storage.close()
