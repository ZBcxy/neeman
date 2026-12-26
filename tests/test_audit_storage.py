
from datetime import datetime, timedelta, timezone

import pytest

from aether.tools.audit import AuditRecord, AuditStorage


@pytest.fixture
def storage(tmp_path):
    return AuditStorage(tmp_path / "test_audit.db")


def create_record(
    execution_id="exec-001",
    tool_name="calculator",
    status="succeeded",
    duration=0.15,
    task_id="task-001",
    tool_call_id="call-001",
):
    now = datetime.now(timezone.utc)

    return AuditRecord(
        execution_id=execution_id,
        tool_name=tool_name,
        started_at=now,
        finished_at=now + timedelta(seconds=duration),
        duration_seconds=duration,
        status=status,
        error=None if status == "succeeded" else "Test error",
        task_id=task_id,
        tool_call_id=tool_call_id,
    )


def test_save_and_get_record(storage):
    record = create_record()

    storage.save(record)

    result = storage.get(record.execution_id)

    assert result is not None
    assert result.execution_id == record.execution_id
    assert result.tool_name == record.tool_name
    assert result.status == record.status
    assert result.task_id == record.task_id
    assert result.tool_call_id == record.tool_call_id


def test_get_missing_record(storage):
    assert storage.get("missing-id") is None


def test_save_duplicate_execution_id(storage):
    record = create_record()

    storage.save(record)

    with pytest.raises(Exception):
        storage.save(record)


def test_list_records(storage):
    first = create_record(
        execution_id="exec-001",
    )
    second = create_record(
        execution_id="exec-002",
        tool_name="get_current_time",
    )

    storage.save(first)
    storage.save(second)

    records = storage.list_records()

    assert len(records) == 2


def test_filter_by_tool_name(storage):
    storage.save(create_record("exec-001", "calculator"))
    storage.save(create_record("exec-002", "get_current_time"))

    records = storage.list_records(
        tool_name="calculator"
    )

    assert len(records) == 1
    assert records[0].tool_name == "calculator"


def test_filter_by_status(storage):
    storage.save(
        create_record("exec-001", status="succeeded")
    )
    storage.save(
        create_record("exec-002", status="failed")
    )

    records = storage.list_records(
        status="failed"
    )

    assert len(records) == 1
    assert records[0].status == "failed"


def test_pagination(storage):
    for index in range(5):
        storage.save(
            create_record(
                execution_id=f"exec-{index:03}",
            )
        )

    first_page = storage.list_records(limit=2, offset=0)
    second_page = storage.list_records(limit=2, offset=2)

    assert len(first_page) == 2
    assert len(second_page) == 2

    first_ids = {record.execution_id for record in first_page}
    second_ids = {record.execution_id for record in second_page}

    assert first_ids.isdisjoint(second_ids)


def test_invalid_pagination(storage):
    with pytest.raises(ValueError):
        storage.list_records(limit=0)

    with pytest.raises(ValueError):
        storage.list_records(offset=-1)


def test_count(storage):
    storage.save(create_record("exec-001", status="succeeded"))
    storage.save(create_record("exec-002", status="failed"))
    storage.save(create_record("exec-003", status="succeeded"))

    assert storage.count() == 3
    assert storage.count(status="succeeded") == 2
    assert storage.count(status="failed") == 1


def test_statistics(storage):
    storage.save(
        create_record(
            "exec-001",
            status="succeeded",
            duration=0.1,
        )
    )
    storage.save(
        create_record(
            "exec-002",
            status="succeeded",
            duration=0.3,
        )
    )
    storage.save(
        create_record(
            "exec-003",
            status="failed",
            duration=0.2,
        )
    )

    stats = storage.get_statistics()

    assert stats["total"] == 3
    assert stats["succeeded"] == 2
    assert stats["success_rate"] == pytest.approx(2 / 3)
    assert stats["by_status"]["failed"]["count"] == 1


def test_delete_record(storage):
    record = create_record()

    storage.save(record)

    assert storage.delete(record.execution_id) is True
    assert storage.get(record.execution_id) is None

    assert storage.delete(record.execution_id) is False


def test_clear_records(storage):
    storage.save(create_record("exec-001"))
    storage.save(create_record("exec-002"))

    storage.clear()

    assert storage.count() == 0


def test_persistence_after_reinitialization(tmp_path):
    db_path = tmp_path / "persistent_audit.db"

    first_storage = AuditStorage(db_path)
    record = create_record()

    first_storage.save(record)

    second_storage = AuditStorage(db_path)
    result = second_storage.get(record.execution_id)

    assert result is not None
    assert result.execution_id == record.execution_id


def test_record_to_dict():
    record = create_record()

    result = record.to_dict()

    assert result["execution_id"] == "exec-001"
    assert result["tool_name"] == "calculator"
    assert result["status"] == "succeeded"
    assert result["task_id"] == "task-001"
    assert result["tool_call_id"] == "call-001"


import asyncio

from aether.tools.base import ToolDefinition, ToolResult
from aether.tools.registry import ToolRegistry
from aether.tools.executor import ToolExecutor


def test_executor_persists_audit_record(tmp_path):
    storage = AuditStorage(tmp_path / "executor_audit.db")

    registry = ToolRegistry()

    registry.register(
        ToolDefinition(
            name="test_tool",
            description="A test tool",
            parameters={
                "type": "object",
                "properties": {},
                "required": [],
                "additionalProperties": False,
            },
            handler=lambda arguments: ToolResult(
                success=True,
                output="ok",
            ),
        )
    )

    executor = ToolExecutor(
        registry,
        audit_storage=storage,
    )

    result = asyncio.run(
        executor.execute("test_tool", {})
    )

    assert result.success is True

    records = storage.list_records()

    assert len(records) == 1
    assert records[0].tool_name == "test_tool"
    assert records[0].status == "succeeded"


def test_executor_persists_failed_execution(tmp_path):
    storage = AuditStorage(tmp_path / "failed_audit.db")

    registry = ToolRegistry()

    registry.register(
        ToolDefinition(
            name="failing_tool",
            description="A failing test tool",
            parameters={
                "type": "object",
                "properties": {},
                "required": [],
                "additionalProperties": False,
            },
            handler=lambda arguments: ToolResult(
                success=False,
                error="Expected failure",
            ),
        )
    )

    executor = ToolExecutor(
        registry,
        audit_storage=storage,
    )

    result = asyncio.run(
        executor.execute("failing_tool", {})
    )

    assert result.success is False

    records = storage.list_records()

    assert len(records) == 1
    assert records[0].status == "failed"
    assert records[0].error == "Expected failure"


def test_executor_works_without_audit_storage():
    registry = ToolRegistry()

    registry.register(
        ToolDefinition(
            name="test_tool",
            description="A test tool",
            parameters={
                "type": "object",
                "properties": {},
                "required": [],
                "additionalProperties": False,
            },
            handler=lambda arguments: ToolResult(
                success=True,
                output="ok",
            ),
        )
    )

    executor = ToolExecutor(registry)

    result = asyncio.run(
        executor.execute("test_tool", {})
    )

    assert result.success is True
    assert len(executor.list_audit_records()) == 1