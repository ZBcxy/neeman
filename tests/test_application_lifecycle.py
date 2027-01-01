import asyncio

import pytest

from neeman.applications import service as service_module
from neeman.applications.approvals import ToolApprovalBroker
from neeman.applications.service import ApplicationService
from neeman.config.paths import PathManager
from neeman.config.secrets import SecretManager
from neeman.config.settings import Settings
from neeman.core.runtime import AgentRuntime
from neeman.core.task_storage import TaskStorage
from neeman.logging.redactor import SecretRedactor
from neeman.tools.audit import AuditStorage


class FakeModelGateway:
    protocol = "openai-compatible"
    model = "fake-model"

    def __init__(self) -> None:
        self.closed = 0

    async def close(self) -> None:
        self.closed += 1

    def get_model_info(self) -> dict:
        return {
            "protocol": self.protocol,
            "model": self.model,
            "base_url": None,
            "provider": None,
        }


def _create_service(
    tmp_path,
    *,
    configure_logging: bool = False,
    gateway: FakeModelGateway | None = None,
) -> ApplicationService:
    return ApplicationService.create(
        path_manager=PathManager(tmp_path),
        settings=Settings(),
        secret_manager=SecretManager(env_file=None),
        model_gateway=gateway or FakeModelGateway(),
        configure_logging=configure_logging,
    )


def test_application_service_create_and_close_owned_resources(tmp_path):
    gateway = FakeModelGateway()
    service = _create_service(tmp_path, gateway=gateway)

    assert service._ownership["runtime"] is True
    assert service._ownership["task_storage"] is True
    assert service._ownership["audit_storage"] is True
    assert service._ownership["approval_broker"] is True
    assert service._ownership.get("logging") is not True
    assert not (tmp_path / "logs").exists()

    counts = {
        "broker": 0,
        "tasks": 0,
        "runtime": 0,
        "task_storage": 0,
        "audit_storage": 0,
    }

    original_broker_close = service.approval_broker.close

    def broker_close() -> None:
        counts["broker"] += 1
        original_broker_close()

    service.approval_broker.close = broker_close

    original_tasks_close = service.tasks.close

    def tasks_close() -> None:
        counts["tasks"] += 1
        original_tasks_close()

    service.tasks.close = tasks_close

    original_runtime_close = service.runtime.close

    async def runtime_close() -> None:
        counts["runtime"] += 1
        await original_runtime_close()

    service.runtime.close = runtime_close

    task_storage = service.runtime.task_storage
    original_task_storage_close = task_storage.close

    def task_storage_close() -> None:
        counts["task_storage"] += 1
        original_task_storage_close()

    task_storage.close = task_storage_close

    audit_storage = service.audit_storage
    original_audit_storage_close = audit_storage.close

    def audit_storage_close() -> None:
        counts["audit_storage"] += 1
        original_audit_storage_close()

    audit_storage.close = audit_storage_close

    asyncio.run(service.close())
    assert gateway.closed == 1
    assert counts == {
        "broker": 1,
        "tasks": 1,
        "runtime": 1,
        "task_storage": 1,
        "audit_storage": 1,
    }

    asyncio.run(service.close())
    assert gateway.closed == 1
    assert counts == {
        "broker": 1,
        "tasks": 1,
        "runtime": 1,
        "task_storage": 1,
        "audit_storage": 1,
    }


def test_injected_runtime_storage_and_broker_are_not_closed(tmp_path):
    pm = PathManager(tmp_path)
    database_path = pm.database_path("data/neeman.db")
    redactor = SecretRedactor()
    secret_manager = SecretManager(env_file=None)
    audit_storage = AuditStorage(database_path)
    task_storage = TaskStorage(database_path, redactor=redactor)
    gateway = FakeModelGateway()
    runtime = AgentRuntime(
        settings=Settings(),
        model_gateway=gateway,
        audit_storage=audit_storage,
        task_storage=task_storage,
        secret_manager=secret_manager,
        redactor=redactor,
    )
    broker = ToolApprovalBroker(redactor=redactor)

    calls: list[str] = []
    original_runtime_close = runtime.close

    async def runtime_close_spy() -> None:
        calls.append("runtime")

    runtime.close = runtime_close_spy
    original_audit_close = audit_storage.close
    audit_storage.close = lambda: calls.append("audit")
    original_task_close = task_storage.close
    task_storage.close = lambda: calls.append("task")
    original_broker_close = broker.close
    broker.close = lambda: calls.append("broker")

    service = ApplicationService(
        runtime,
        approval_broker=broker,
        audit_storage=audit_storage,
        redactor=redactor,
        secret_manager=secret_manager,
        path_manager=pm,
    )
    try:
        asyncio.run(service.close())
        assert calls == []
        assert service._ownership.get("runtime") is not True
        assert service._ownership.get("approval_broker") is not True
    finally:
        asyncio.run(original_runtime_close())
        original_task_close()
        original_audit_close()
        original_broker_close()


def test_create_rolls_back_created_resources_on_failure(tmp_path, monkeypatch):
    real_audit = service_module.AuditStorage
    closed: list[str] = []

    class TrackingAuditStorage(real_audit):
        def close(self) -> None:
            closed.append("audit")
            super().close()

    class ExplodingTaskStorage:
        def __init__(self, *args, **kwargs):
            raise RuntimeError("task storage init boom")

    monkeypatch.setattr(service_module, "AuditStorage", TrackingAuditStorage)
    monkeypatch.setattr(service_module, "TaskStorage", ExplodingTaskStorage)

    with pytest.raises(RuntimeError, match="task storage init boom"):
        _create_service(tmp_path)

    assert closed == ["audit"]


def test_logging_initialization_failure_rolls_back_all_resources(
    tmp_path, monkeypatch
):
    real_audit = service_module.AuditStorage
    real_task = service_module.TaskStorage
    closed: list[str] = []

    class TrackingAuditStorage(real_audit):
        def close(self) -> None:
            closed.append("audit")
            super().close()

    class TrackingTaskStorage(real_task):
        def close(self) -> None:
            closed.append("task")
            super().close()

    def failing_setup_logging(*args, **kwargs):
        closed.append("setup")
        raise RuntimeError("logging setup boom")

    def fake_shutdown_logging():
        closed.append("shutdown")

    monkeypatch.setattr(service_module, "AuditStorage", TrackingAuditStorage)
    monkeypatch.setattr(service_module, "TaskStorage", TrackingTaskStorage)
    monkeypatch.setattr(service_module, "setup_logging", failing_setup_logging)
    monkeypatch.setattr(service_module, "shutdown_logging", fake_shutdown_logging)

    gateway = FakeModelGateway()
    with pytest.raises(RuntimeError, match="logging setup boom"):
        _create_service(tmp_path, configure_logging=True, gateway=gateway)

    assert "setup" in closed
    assert "task" in closed
    assert "audit" in closed
    assert gateway.closed == 1
    assert closed[0] == "setup"
    assert closed[1] == "shutdown"
    assert closed[-1] == "audit"
    assert closed.index("task") < closed.index("audit")
    assert closed.index("shutdown") < closed.index("task")


def test_create_rollback_does_not_mask_original_exception(tmp_path, monkeypatch):
    real_audit = service_module.AuditStorage

    class FailingCloseAuditStorage(real_audit):
        def close(self) -> None:
            raise RuntimeError("cleanup boom")

    def failing_setup_logging(*args, **kwargs):
        raise ValueError("logging setup boom")

    def fake_shutdown_logging():
        return None

    monkeypatch.setattr(service_module, "AuditStorage", FailingCloseAuditStorage)
    monkeypatch.setattr(service_module, "setup_logging", failing_setup_logging)
    monkeypatch.setattr(service_module, "shutdown_logging", fake_shutdown_logging)

    with pytest.raises(ValueError, match="logging setup boom") as exc_info:
        _create_service(tmp_path, configure_logging=True)

    notes = getattr(exc_info.value, "__notes__", [])
    assert any("cleanup boom" in note for note in notes)


def test_configure_logging_uses_path_manager_log_directory(tmp_path, monkeypatch):
    real_setup = service_module.setup_logging
    captured: dict = {}

    def setup_spy(**kwargs):
        captured.update(kwargs)
        return real_setup(**kwargs)

    monkeypatch.setattr(service_module, "setup_logging", setup_spy)

    service = _create_service(tmp_path, configure_logging=True)
    try:
        assert captured["console"] is False
        assert captured["log_dir"] == PathManager(tmp_path).resolve("logs")
        assert captured["secret_manager"] is service.secret_manager
        assert captured["redactor"] is service.redactor
        assert (tmp_path / "logs").is_dir()
    finally:
        asyncio.run(service.close())


def test_default_path_manager_uses_neeman_home_for_logging(tmp_path, monkeypatch):
    monkeypatch.setenv("NEEMAN_HOME", str(tmp_path))
    gateway = FakeModelGateway()
    service = ApplicationService.create(
        settings=Settings(),
        secret_manager=SecretManager(env_file=None),
        model_gateway=gateway,
        configure_logging=True,
    )
    try:
        assert (tmp_path / "logs").is_dir()
    finally:
        asyncio.run(service.close())


def test_close_continues_after_failures_and_reports_all(tmp_path, monkeypatch):
    service = _create_service(tmp_path, configure_logging=True)
    calls: list[str] = []

    original_broker_close = service.approval_broker.close

    def failing_broker_close() -> None:
        calls.append("broker")
        raise RuntimeError("broker close boom")

    service.approval_broker.close = failing_broker_close

    original_tasks_close = service.tasks.close

    def tasks_close() -> None:
        calls.append("tasks")
        original_tasks_close()

    service.tasks.close = tasks_close

    original_runtime_close = service.runtime.close

    async def failing_runtime_close() -> None:
        calls.append("runtime")
        raise RuntimeError("runtime close boom")

    service.runtime.close = failing_runtime_close

    task_storage = service.runtime.task_storage
    original_task_storage_close = task_storage.close

    def failing_task_storage_close() -> None:
        calls.append("task_storage")
        raise RuntimeError("task storage close boom")

    task_storage.close = failing_task_storage_close

    audit_storage = service.audit_storage
    original_audit_storage_close = audit_storage.close

    def audit_storage_close() -> None:
        calls.append("audit_storage")
        # Keep the real connection for explicit cleanup in finally.

    audit_storage.close = audit_storage_close

    real_shutdown_logging = service_module.shutdown_logging

    def failing_shutdown_logging() -> None:
        calls.append("logging")
        raise RuntimeError("logging close boom")

    monkeypatch.setattr(
        service_module, "shutdown_logging", failing_shutdown_logging
    )

    try:
        with pytest.raises(RuntimeError) as exc_info:
            asyncio.run(service.close())
        message = str(exc_info.value)
        assert "broker close boom" in message
        assert "runtime close boom" in message
        assert "task storage close boom" in message
        assert "logging close boom" in message
        assert calls == [
            "broker",
            "tasks",
            "runtime",
            "task_storage",
            "audit_storage",
            "logging",
        ]
    finally:
        real_shutdown_logging()
        original_task_storage_close()
        original_audit_storage_close()
        asyncio.run(original_runtime_close())
        original_broker_close()
