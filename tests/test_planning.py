import json

import pytest

from aether.config.secrets import SecretManager
from aether.config.settings import RuntimeSettings, Settings
from aether.core.runtime import AgentRuntime
from aether.core.task import AgentTask, TaskStatus
from aether.core.task_storage import TaskStorage
from aether.planning.engine import PlanningEngine, PlanningError
from aether.planning.models import (
    ExecutionPlan,
    PlanStatus,
    PlanStep,
    PlanStepStatus,
)
from aether.tools.protocol import AssistantTurn
from aether.tools.registry import ToolRegistry


class FakePlanningModel:
    provider = "openai"

    def __init__(self, planning_responses, execution_responses=None):
        self.planning_responses = list(planning_responses)
        self.execution_responses = list(execution_responses or [])
        self.generate_calls = []
        self.turn_calls = 0

    async def generate(self, messages, max_tokens=None):
        self.generate_calls.append(messages)
        if not self.planning_responses:
            raise AssertionError("No fake planning response remains.")
        return self.planning_responses.pop(0)

    async def generate_turn(self, messages, tools):
        self.turn_calls += 1
        if self.execution_responses:
            return self.execution_responses.pop(0)
        return AssistantTurn(content="step output")

    def get_model_info(self):
        return {"provider": self.provider, "model": "fake-planner"}

    async def close(self):
        return None


def plan_json(*steps):
    return json.dumps({"steps": list(steps)})


def step(step_id, description, depends_on=None):
    return {
        "id": step_id,
        "description": description,
        "depends_on": depends_on or [],
    }


def create_planning_runtime(model, storage=None):
    return AgentRuntime(
        model_gateway=model,
        tool_registry=ToolRegistry(),
        register_builtins=False,
        approval_handler=lambda _call: True,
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


def test_execution_plan_rejects_dependency_cycles():
    with pytest.raises(ValueError, match="cycle"):
        ExecutionPlan(
            goal="cycle",
            steps=[
                PlanStep("first", step_id="a", depends_on=["b"]),
                PlanStep("second", step_id="b", depends_on=["a"]),
            ],
        )


def test_execution_plan_only_exposes_steps_with_completed_dependencies():
    plan = ExecutionPlan(
        goal="ordered work",
        steps=[
            PlanStep("first", step_id="a"),
            PlanStep("second", step_id="b", depends_on=["a"]),
        ],
    )
    assert [item.step_id for item in plan.ready_steps()] == ["a"]
    plan.steps[0].set_status(PlanStepStatus.COMPLETED)
    assert [item.step_id for item in plan.ready_steps()] == ["b"]


def test_execution_plan_round_trip_preserves_status_and_dependencies():
    plan = ExecutionPlan(
        goal="round trip",
        steps=[
            PlanStep(
                "first",
                step_id="one",
                status=PlanStepStatus.COMPLETED,
                result="done",
            ),
            PlanStep("second", step_id="two", depends_on=["one"]),
        ],
        status=PlanStatus.PAUSED,
    )
    restored = ExecutionPlan.from_dict(plan.to_dict())
    assert restored.status == PlanStatus.PAUSED
    assert restored.steps[0].result == "done"
    assert restored.steps[1].depends_on == ["one"]


@pytest.mark.asyncio
async def test_planning_engine_creates_a_locally_validated_plan():
    model = FakePlanningModel([
        plan_json(
            step("step_1", "Inspect the input."),
            step("step_2", "Produce the output.", ["step_1"]),
        )
    ])
    engine = PlanningEngine(model, max_steps=4)
    plan = await engine.create_plan("Process the input.")
    assert len(plan.steps) == 2
    assert plan.ready_steps()[0].step_id == "step_1"


@pytest.mark.asyncio
async def test_planning_engine_rejects_invalid_json_and_unknown_dependencies():
    engine = PlanningEngine(FakePlanningModel(["not json"]))
    with pytest.raises(PlanningError, match="invalid JSON"):
        await engine.create_plan("Do work.")

    engine = PlanningEngine(FakePlanningModel([
        plan_json(step("step_1", "Do work.", ["missing"]))
    ]))
    with pytest.raises(PlanningError, match="failed validation"):
        await engine.create_plan("Do work.")


@pytest.mark.asyncio
async def test_planning_engine_requires_explicit_completion_evidence():
    engine = PlanningEngine(FakePlanningModel([
        json.dumps({"complete": False, "reason": "No evidence."})
    ]))
    complete, reason = await engine.validate_step_result(
        "goal",
        PlanStep("perform action", step_id="step_1"),
        "I might have done it.",
    )
    assert complete is False
    assert reason == "No evidence."


@pytest.mark.asyncio
async def test_runtime_executes_and_verifies_a_planned_task():
    model = FakePlanningModel(
        [
            plan_json(step("step_1", "Answer the request.")),
            json.dumps({"complete": True, "reason": "The answer is present."}),
            json.dumps({"complete": True, "reason": "The overall goal is satisfied."}),
        ]
    )
    storage = TaskStorage(":memory:")
    runtime = create_planning_runtime(model, storage)
    task = await runtime.create_task("Answer a simple request.")

    completed = await runtime.run_task(task.task_id)

    assert completed.status == TaskStatus.COMPLETED
    assert completed.plan.status == PlanStatus.COMPLETED
    assert completed.plan.steps[0].status == PlanStepStatus.COMPLETED
    assert completed.plan.steps[0].result == "step output"
    assert storage.get(task.task_id).status == TaskStatus.COMPLETED
    assert len(model.generate_calls) == 3


@pytest.mark.asyncio
async def test_runtime_replans_after_bounded_step_retries():
    model = FakePlanningModel(
        [
            plan_json(step("step_1", "Attempt the original approach.")),
            json.dumps({"complete": False, "reason": "The result is incomplete."}),
            json.dumps({"complete": False, "reason": "The result is still incomplete."}),
            plan_json(step("step_1", "Use a corrected approach.")),
            json.dumps({"complete": True, "reason": "Corrected result verified."}),
            json.dumps({"complete": True, "reason": "The overall goal is satisfied."}),
        ]
    )
    runtime = create_planning_runtime(model)
    task = await runtime.create_task("Complete the request.")
    completed = await runtime.run_task(task.task_id)

    assert completed.status == TaskStatus.COMPLETED
    assert completed.replan_count == 1
    assert completed.plan.revision == 2
    assert completed.plan.steps[0].status == PlanStepStatus.COMPLETED
    assert completed.plan.steps[0].step_id == "r2_step_1"
    assert model.turn_calls == 3


def test_task_storage_round_trip_persists_plan_progress(tmp_path):
    database = tmp_path / "tasks.db"
    storage = TaskStorage(database)
    task = AgentTask(
        goal="persist this",
        plan=ExecutionPlan(
            goal="persist this",
            steps=[
                PlanStep(
                    "first",
                    step_id="step_1",
                    status=PlanStepStatus.COMPLETED,
                    result="done",
                )
            ],
            status=PlanStatus.PAUSED,
        ),
        status=TaskStatus.PAUSED,
    )
    storage.save(task)
    storage.close()
    reopened = TaskStorage(database)
    restored = reopened.get(task.task_id)
    assert restored is not None
    assert restored.status == TaskStatus.PAUSED
    assert restored.plan.steps[0].result == "done"
    assert reopened.list_tasks()[0].task_id == task.task_id
    reopened.close()


@pytest.mark.asyncio
async def test_load_task_marks_in_flight_step_interrupted_and_requires_reconciliation(tmp_path):
    storage = TaskStorage(tmp_path / "recovery.db")
    task = AgentTask(
        goal="recover this",
        status=TaskStatus.RUNNING,
        plan=ExecutionPlan(
            goal="recover this",
            status=PlanStatus.RUNNING,
            steps=[
                PlanStep(
                    "possibly side-effecting action",
                    step_id="step_1",
                    status=PlanStepStatus.RUNNING,
                    attempts=1,
                )
            ],
        ),
    )
    storage.save(task)
    runtime = create_planning_runtime(FakePlanningModel([]), storage)

    loaded = runtime.load_task(task.task_id)

    assert loaded.status == TaskStatus.PAUSED
    assert loaded.plan.steps[0].status == PlanStepStatus.INTERRUPTED
    with pytest.raises(RuntimeError, match="Reconcile"):
        await runtime.run_task(task.task_id)
    with pytest.raises(ValueError, match="not interrupted"):
        runtime.resolve_interrupted_step(
            task.task_id,
            "missing",
            completed=True,
            result="done",
        )

    runtime.resolve_interrupted_step(
        task.task_id,
        "step_1",
        completed=True,
        result="Operator-confirmed completion.",
    )
    assert loaded.plan.steps[0].status == PlanStepStatus.COMPLETED
    assert storage.get(task.task_id).plan.steps[0].status == PlanStepStatus.COMPLETED
    storage.close()



def test_task_storage_redacts_secrets_from_persisted_goal_and_results():
    from aether.logging.redactor import REDACTED, SecretRedactor

    storage = TaskStorage(
        ":memory:",
        redactor=SecretRedactor(secrets=["phase-three-test-secret"]),
    )
    task = AgentTask(
        goal="Use phase-three-test-secret for this task.",
        plan=ExecutionPlan(
            goal="Use phase-three-test-secret for this task.",
            steps=[
                PlanStep(
                    "Return the result.",
                    step_id="step_1",
                    status=PlanStepStatus.COMPLETED,
                    result="phase-three-test-secret",
                )
            ],
        ),
    )
    storage.save(task)
    restored = storage.get(task.task_id)
    assert REDACTED in restored.goal
    assert restored.plan.steps[0].result == REDACTED
    storage.close()


def test_resolving_interrupted_step_for_retry_restores_attempt_budget():
    storage = TaskStorage(":memory:")
    task = AgentTask(
        goal="retry after interruption",
        status=TaskStatus.PAUSED,
        plan=ExecutionPlan(
            goal="retry after interruption",
            status=PlanStatus.PAUSED,
            steps=[
                PlanStep(
                    "perform action",
                    step_id="step_1",
                    status=PlanStepStatus.INTERRUPTED,
                    attempts=2,
                    max_attempts=2,
                )
            ],
        ),
    )
    storage.save(task)
    runtime = create_planning_runtime(FakePlanningModel([]), storage)
    runtime.tasks[task.task_id] = task

    runtime.resolve_interrupted_step(
        task.task_id,
        "step_1",
        completed=False,
    )

    assert task.plan.steps[0].status == PlanStepStatus.PENDING
    assert task.plan.steps[0].attempts == 1
    storage.close()



@pytest.mark.asyncio
async def test_replanning_preserves_completed_steps_without_repeating_them():
    previous = ExecutionPlan(
        goal="complete a multi-step task",
        revision=1,
        steps=[
            PlanStep(
                "completed work",
                step_id="step_1",
                status=PlanStepStatus.COMPLETED,
                result="already done",
            ),
            PlanStep(
                "failed work",
                step_id="step_2",
                status=PlanStepStatus.FAILED,
                result="incomplete output",
                error="The output was incomplete.",
            ),
        ],
    )
    model = FakePlanningModel([
        plan_json(step("step_1", "Continue with the remaining work."))
    ])
    engine = PlanningEngine(model)
    revised = await engine.replan(
        previous.goal,
        previous,
        "The second step did not complete.",
    )

    assert revised.revision == 2
    assert revised.steps[0].step_id == "step_1"
    assert revised.steps[0].status == PlanStepStatus.COMPLETED
    assert revised.steps[0].result == "already done"
    assert revised.steps[1].step_id == "r2_step_1"
    assert revised.steps[1].status == PlanStepStatus.PENDING



@pytest.mark.asyncio
async def test_runtime_replans_when_all_steps_finish_but_goal_is_not_verified():
    model = FakePlanningModel([
        plan_json(step("step_1", "Complete the first approach.")),
        json.dumps({"complete": True, "reason": "The step output is valid."}),
        json.dumps({"complete": False, "reason": "The overall goal remains incomplete."}),
        plan_json(step("step_1", "Complete the missing part.")),
        json.dumps({"complete": True, "reason": "The missing part is complete."}),
        json.dumps({"complete": True, "reason": "The overall goal is now satisfied."}),
    ])
    runtime = create_planning_runtime(model)
    task = await runtime.create_task("Complete the full goal.")
    completed = await runtime.run_task(task.task_id)

    assert completed.status == TaskStatus.COMPLETED
    assert completed.replan_count == 1
    assert completed.plan.revision == 2
    assert [item.status for item in completed.plan.steps] == [
        PlanStepStatus.COMPLETED,
        PlanStepStatus.COMPLETED,
    ]
