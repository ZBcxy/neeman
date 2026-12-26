import json

import pytest

from aether.planning.engine import PlanningEngine
from aether.planning.models import PlanStep


class EvidenceModel:
    def __init__(self):
        self.generate_calls = []

    async def generate(self, messages, max_tokens=None):
        self.generate_calls.append(messages)
        return json.dumps({
            "complete": True,
            "reason": "Tool output confirms it.",
        })


@pytest.mark.asyncio
async def test_step_review_receives_tool_evidence():
    evidence = [
        {
            "call_id": "call-evidence",
            "name": "echo",
            "success": True,
            "output": "observed value",
        }
    ]
    model = EvidenceModel()
    engine = PlanningEngine(model)
    await engine.validate_step_result(
        "complete a task",
        PlanStep("call echo", step_id="step_1"),
        "The tool returned a value.",
        evidence=evidence,
    )
    prompt = model.generate_calls[0][1]["content"]
    assert "observed value" in prompt
