import asyncio
import sqlite3
from pathlib import Path
from types import SimpleNamespace

import pytest

from aether.config.secrets import SecretManager
from aether.config.settings import ModelSettings, Settings
from aether.core.runtime import AgentRuntime
from aether.logging.redactor import REDACTED, SecretRedactor
from aether.models import gateway as gateway_module
from aether.models.gateway import ModelGateway
from aether.tools.audit import AuditRecord, AuditStorage
from aether.tools.base import ToolDefinition, ToolResult
from aether.tools.executor import ToolExecutor
from aether.tools.protocol import AssistantTurn, ToolCall, ToolCallStatus
from aether.tools.registry import ToolRegistry
from aether.tools.tool_controller import ToolController


class FakeModel:
    provider = "openai"

    def __init__(self):
        self.calls = 0

    def get_model_info(self):
        return {"provider": self.provider, "model": "fake-model"}

    async def generate_turn(self, messages, tools):
        self.calls += 1
        if self.calls == 1:
            return AssistantTurn(
                tool_calls=[
                    ToolCall(
                        call_id="call-1",
                        name="echo",
                        arguments={"value": "hello"},
                    )
                ],
                finish_reason="tool_calls",
            )
        return AssistantTurn(content="completed")

    async def close(self):
        return None


def _object_schema():
    return {
        "type": "object",
        "properties": {"value": {"type": "string"}},
        "required": ["value"],
        "additionalProperties": False,
    }


def test_model_gateway_uses_typed_settings_and_injected_secrets(monkeypatch):
    captured = {}

    def fake_client(**kwargs):
        captured.update(kwargs)
        return SimpleNamespace(close=lambda: None)

    monkeypatch.delenv("AETHER_ADAPTER", raising=False)
    monkeypatch.delenv("AETHER_PROVIDER", raising=False)
    monkeypatch.setenv("OPENAI_API_KEY", "test-openai-key")
    monkeypatch.delenv("OPENAI_MODEL", raising=False)
    monkeypatch.setattr(gateway_module, "AsyncOpenAI", fake_client)

    settings = ModelSettings(
        provider="openai",
        model="test-model",
        temperature=0.25,
        max_tokens=1234,
        timeout=17,
        base_url="https://example.invalid/v1",
    )
    gateway = ModelGateway(
        settings=settings,
        secret_manager=SecretManager(env_file=None),
    )

    assert gateway.provider == "openai"
    assert gateway.model == "test-model"
    assert gateway.temperature == 0.25
    assert gateway.max_tokens == 1234
    assert gateway.timeout == 17
    assert captured["api_key"] == "test-openai-key"
    assert captured["base_url"] == "https://example.invalid/v1"
    assert captured["timeout"] == 17


def test_model_gateway_environment_provider_override(monkeypatch):
    monkeypatch.delenv("AETHER_ADAPTER", raising=False)
    monkeypatch.setenv("AETHER_PROVIDER", "deepseek")
    monkeypatch.setenv("DEEPSEEK_API_KEY", "test-deepseek-key")
    monkeypatch.setenv("DEEPSEEK_MODEL", "deepseek-flash")
    monkeypatch.delenv("DEEPSEEK_BASE_URL", raising=False)
    monkeypatch.setattr(
        gateway_module,
        "AsyncOpenAI",
        lambda **kwargs: SimpleNamespace(**kwargs),
    )

    gateway = ModelGateway(
        settings=ModelSettings(provider="openai", model="gpt-4o"),
        secret_manager=SecretManager(env_file=None),
    )

    assert gateway.provider == "deepseek"
    assert gateway.model == "deepseek-flash"
    assert gateway.client.base_url == "https://api.deepseek.com"


def test_empty_registry_can_be_intentionally_preserved():
    registry = ToolRegistry()
    runtime = AgentRuntime(
        model_gateway=FakeModel(),
        tool_registry=registry,
        register_builtins=False,
        secret_manager=SecretManager(env_file=None),
    )

    assert runtime.tool_registry.count() == 0


@pytest.mark.asyncio
async def test_executor_redacts_output_and_persists_correlation(tmp_path):
    registry = ToolRegistry()
    registry.register(
        ToolDefinition(
            name="echo",
            description="Return a test value",
            parameters=_object_schema(),
            handler=lambda args: ToolResult(
                success=True,
                output={
                    "api_key": "should-not-appear",
                    "message": f"credential={args['value']}",
                },
            ),
        )
    )
    storage = AuditStorage(tmp_path / "audit.db")
    executor = ToolExecutor(
        registry,
        audit_storage=storage,
        redactor=SecretRedactor(secrets=["hello"]),
    )

    result = await executor.execute(
        "echo",
        {"value": "hello"},
        task_id="task-123",
        tool_call_id="call-456",
    )

    assert result.success is True
    assert result.output["api_key"] == REDACTED
    assert result.output["message"] == f"credential={REDACTED}"

    records = storage.list_records()
    assert len(records) == 1
    assert records[0].task_id == "task-123"
    assert records[0].tool_call_id == "call-456"


@pytest.mark.asyncio
async def test_executor_redacts_handler_exceptions():
    registry = ToolRegistry()

    def fail(_args):
        raise RuntimeError("request included test-secret-value")

    registry.register(
        ToolDefinition(
            name="fail",
            description="Raises a synthetic error",
            parameters={"type": "object"},
            handler=fail,
        )
    )
    executor = ToolExecutor(
        registry,
        redactor=SecretRedactor(secrets=["test-secret-value"]),
    )

    result = await executor.execute("fail", {})

    assert result.success is False
    assert "test-secret-value" not in result.error
    assert REDACTED in result.error


@pytest.mark.asyncio
async def test_runtime_passes_task_and_tool_call_ids_to_audit(tmp_path):
    registry = ToolRegistry()
    registry.register(
        ToolDefinition(
            name="echo",
            description="Echo a value",
            parameters=_object_schema(),
            handler=lambda args: ToolResult(
                success=True,
                output=args["value"],
            ),
        )
    )
    storage = AuditStorage(tmp_path / "runtime-audit.db")
    runtime = AgentRuntime(
        model_gateway=FakeModel(),
        tool_registry=registry,
        approval_handler=lambda _call: True,
        audit_storage=storage,
        secret_manager=SecretManager(env_file=None),
    )

    task = await runtime.create_task("run echo")
    completed = await runtime.run_task(task.task_id)

    assert completed.status.value == "completed"
    records = storage.list_records()
    assert len(records) == 1
    assert records[0].task_id == task.task_id
    assert records[0].tool_call_id == "call-1"
    assert storage.list_records(task_id=task.task_id) == records
    assert storage.list_records(tool_call_id="call-1") == records
    assert storage.count(task_id=task.task_id) == 1


@pytest.mark.asyncio
async def test_rejected_tool_call_is_audited_without_handler_side_effect(tmp_path):
    side_effects = []
    registry = ToolRegistry()
    registry.register(
        ToolDefinition(
            name="echo",
            description="Echo a value",
            parameters=_object_schema(),
            handler=lambda args: (
                side_effects.append(args["value"])
                or ToolResult(success=True, output=args["value"])
            ),
        )
    )
    storage = AuditStorage(tmp_path / "rejected-audit.db")
    runtime = AgentRuntime(
        model_gateway=FakeModel(),
        tool_registry=registry,
        approval_handler=lambda _call: False,
        audit_storage=storage,
        secret_manager=SecretManager(env_file=None),
    )

    task = await runtime.create_task("try echo")
    await runtime.run_task(task.task_id)

    assert side_effects == []
    records = storage.list_records()
    assert len(records) == 1
    assert records[0].status == "rejected"
    assert records[0].task_id == task.task_id
    assert records[0].tool_call_id == "call-1"

def test_audit_storage_migrates_legacy_schema(tmp_path):
    database = tmp_path / "legacy.db"
    with sqlite3.connect(database) as connection:
        connection.execute(
            """
            CREATE TABLE audit_records (
                execution_id TEXT PRIMARY KEY,
                tool_name TEXT NOT NULL,
                started_at TEXT NOT NULL,
                finished_at TEXT NOT NULL,
                duration_seconds REAL NOT NULL,
                status TEXT NOT NULL,
                error TEXT
            )
            """
        )

    storage = AuditStorage(database)
    with sqlite3.connect(database) as connection:
        columns = {
            row[1]
            for row in connection.execute(
                "PRAGMA table_info(audit_records)"
            ).fetchall()
        }

    assert "task_id" in columns
    assert "tool_call_id" in columns

    record = AuditRecord(
        execution_id="execution-1",
        tool_name="echo",
        started_at=__import__("datetime").datetime.now(
            __import__("datetime").timezone.utc
        ),
        finished_at=__import__("datetime").datetime.now(
            __import__("datetime").timezone.utc
        ),
        duration_seconds=0.01,
        status="succeeded",
        task_id="task-1",
        tool_call_id="call-1",
    )
    storage.save(record)
    assert storage.get("execution-1").task_id == "task-1"


def test_model_settings_reject_non_finite_timeout():
    with pytest.raises(ValueError):
        ModelSettings(timeout=float("inf"))


def test_in_memory_audit_storage_survives_connection_boundaries():
    storage = AuditStorage(":memory:")
    record = AuditRecord(
        execution_id="memory-execution",
        tool_name="echo",
        started_at=__import__("datetime").datetime.now(
            __import__("datetime").timezone.utc
        ),
        finished_at=__import__("datetime").datetime.now(
            __import__("datetime").timezone.utc
        ),
        duration_seconds=0.0,
        status="succeeded",
    )

    storage.save(record)
    assert storage.get("memory-execution") is not None
    assert storage.count() == 1
    storage.close()


@pytest.mark.asyncio
async def test_standalone_tool_controller_requires_approval_by_default():
    side_effects = []
    registry = ToolRegistry()
    registry.register(
        ToolDefinition(
            name="side-effect",
            description="A visible side effect",
            parameters={"type": "object"},
            handler=lambda _args: (
                side_effects.append("ran")
                or ToolResult(success=True, output="ran")
            ),
        )
    )
    executor = ToolExecutor(registry)
    controller = ToolController(registry, executor)

    result = await controller.handle_call(
        ToolCall(call_id="call-default", name="side-effect")
    )

    assert result.status == ToolCallStatus.REJECTED
    assert side_effects == []
    assert executor.audit_log[0].status == "rejected"


@pytest.mark.asyncio
async def test_invalid_approval_handler_fails_closed_and_is_audited():
    side_effects = []
    registry = ToolRegistry()
    registry.register(
        ToolDefinition(
            name="guarded",
            description="A guarded side effect",
            parameters={"type": "object"},
            handler=lambda _args: (
                side_effects.append("ran")
                or ToolResult(success=True, output="ran")
            ),
        )
    )
    executor = ToolExecutor(registry)
    controller = ToolController(
        registry,
        executor,
        approval_handler=lambda _call: "yes",
    )

    result = await controller.handle_call(
        ToolCall(call_id="call-invalid-approval", name="guarded")
    )

    assert result.status == ToolCallStatus.FAILED
    assert side_effects == []
    assert executor.audit_log[0].status == "failed"
