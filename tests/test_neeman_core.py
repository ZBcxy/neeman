import pytest

from neeman.config.loader import SettingsLoader
from neeman.config.secrets import SecretManager
from neeman.config.settings import (
    Settings,
    ModelSettings,
    RuntimeSettings,
    reject_sensitive_fields,
)
from neeman.core.task import AgentTask, TaskStatus
from neeman.planning.models import (
    DirectResponse,
    ExecutionPlan,
    PlanStep,
)
from neeman.security.tool_permission import (
    ToolPermission,
    ToolPermissionPolicy,
)
from neeman.tools.base import ToolDefinition, ToolResult
from neeman.tools.registry import ToolRegistry


# -------------------------------
# Configuration tests
# -------------------------------

def test_default_settings_load():
    settings = Settings.from_dict({})
    assert settings.app.name == "NE'EMAN"
    assert settings.model.protocol == "openai-compatible"


def test_settings_save_and_reload(tmp_path):
    path = tmp_path / "settings.json"
    loader = SettingsLoader(config_path=path)

    settings = Settings.from_dict({
        "model": {"model": "test-model"}
    })

    loader.save(settings)
    loaded = loader.load()

    assert loaded.model.model == "test-model"


def test_sensitive_config_is_rejected():
    with pytest.raises(ValueError):
        reject_sensitive_fields({
            "model": {"api_key": "should-not-be-here"}
        })


def test_invalid_temperature_is_rejected():
    with pytest.raises(ValueError):
        ModelSettings(temperature=3)


def test_invalid_runtime_limit_is_rejected():
    with pytest.raises(ValueError):
        RuntimeSettings(max_tool_rounds=0)


# -------------------------------
# Secret manager tests
# -------------------------------

def test_secret_set_and_get(monkeypatch):
    monkeypatch.delenv("NEEMAN_TEST_KEY", raising=False)

    manager = SecretManager(env_file=None)
    manager.set_secret("NEEMAN_TEST_KEY", "test-value")

    assert manager.get_secret("NEEMAN_TEST_KEY") == "test-value"


def test_missing_required_secret():
    manager = SecretManager(env_file=None)

    with pytest.raises(ValueError):
        manager.get_secret(
            "NEEMAN_TEST_MISSING",
            required=True
        )


def test_secret_remove(monkeypatch):
    monkeypatch.setenv("NEEMAN_TEST_REMOVE", "temporary")

    manager = SecretManager(env_file=None)

    assert manager.remove_secret("NEEMAN_TEST_REMOVE")
    assert manager.get_secret("NEEMAN_TEST_REMOVE") is None


# -------------------------------
# Task tests
# -------------------------------

def test_task_creation():
    task = AgentTask(goal="Test NEEMAN")

    assert task.status == TaskStatus.CREATED
    assert task.goal == "Test NEEMAN"


def test_task_serialization_roundtrip():
    task = AgentTask(goal="Serialization test")
    restored = AgentTask.from_dict(task.to_dict())

    assert restored.task_id == task.task_id
    assert restored.goal == task.goal
    assert restored.status == task.status


def test_task_status_transition():
    task = AgentTask(goal="Status test")
    task.set_status(TaskStatus.COMPLETED)

    assert task.status == TaskStatus.COMPLETED


# -------------------------------
# Planning tests
# -------------------------------

def test_direct_response():
    response = DirectResponse(
        goal="Hello",
        content="Hello there"
    )

    assert response.to_dict()["content"] == "Hello there"


def test_execution_plan_creation():
    step1 = PlanStep(
        step_id="step_1",
        description="Inspect project"
    )

    step2 = PlanStep(
        step_id="step_2",
        description="Write report",
        depends_on=["step_1"]
    )

    plan = ExecutionPlan(
        goal="Test plan",
        steps=[step1, step2]
    )

    assert len(plan.steps) == 2
    assert plan.steps[1].depends_on == ["step_1"]


def test_invalid_plan_dependency_is_rejected():
    step = PlanStep(
        step_id="step_1",
        description="Invalid step",
        depends_on=["missing_step"]
    )

    with pytest.raises(ValueError):
        ExecutionPlan(
            goal="Invalid plan",
            steps=[step]
        )


# -------------------------------
# Permission tests
# -------------------------------

def test_default_permission_requires_approval():
    policy = ToolPermissionPolicy()

    decision = policy.check("example_tool")

    assert decision.allowed
    assert decision.requires_approval


def test_denied_tool_is_blocked():
    policy = ToolPermissionPolicy(
        default_permission=ToolPermission.DENY
    )

    decision = policy.check("dangerous_tool")

    assert not decision.allowed
    assert not decision.requires_approval


def test_explicit_allow_permission():
    policy = ToolPermissionPolicy(
        default_permission=ToolPermission.DENY
    )

    policy.set_permission(
        "safe_tool",
        ToolPermission.ALLOW
    )

    assert policy.check("safe_tool").allowed


# -------------------------------
# Tool registry tests
# -------------------------------

def make_test_tool(name):
    return ToolDefinition(
        name=name,
        description="Test tool",
        parameters={"type": "object"},
        handler=lambda args: ToolResult(
            success=True,
            output="ok"
        )
    )


def test_tool_registration():
    registry = ToolRegistry()
    registry.register(make_test_tool("test_tool"))

    assert registry.exists("test_tool")
    assert registry.count() == 1


def test_duplicate_tool_registration_is_rejected():
    registry = ToolRegistry()
    registry.register(make_test_tool("duplicate"))

    with pytest.raises(ValueError):
        registry.register(make_test_tool("duplicate"))


def test_tool_unregister():
    registry = ToolRegistry()
    registry.register(make_test_tool("remove_me"))

    assert registry.unregister("remove_me")
    assert not registry.exists("remove_me")


def test_missing_tool_returns_none():
    registry = ToolRegistry()

    assert registry.get("missing") is None
