import pytest

from datetime import datetime, timezone

from aether.tools.base import ToolDefinition, ToolResult
from aether.tools.registry import ToolRegistry
from aether.tools.executor import ToolExecutor, ExecutionRecord


def create_executor(handler=None):
    if handler is None:
        def handler(arguments):
            return ToolResult(
                success=True,
                output="ok",
            )

    registry = ToolRegistry()

    registry.register(
        ToolDefinition(
            name="audit_test",
            description="Audit test tool.",
            parameters={
                "type": "object",
                "properties": {},
                "required": [],
            },
            handler=handler,
        )
    )

    return ToolExecutor(registry)


@pytest.mark.asyncio
async def test_successful_execution_creates_audit_record():
    executor = create_executor()

    result = await executor.execute("audit_test", {})

    records = executor.list_audit_records()

    assert result.success is True
    assert len(records) == 1

    record = records[0]

    assert record.tool_name == "audit_test"
    assert record.status == "succeeded"
    assert record.execution_id
    assert record.duration_seconds >= 0
    assert record.started_at <= record.finished_at


@pytest.mark.asyncio
async def test_failed_execution_creates_audit_record():
    def failing_handler(arguments):
        raise RuntimeError("Audit failure")

    executor = create_executor(failing_handler)

    result = await executor.execute("audit_test", {})

    records = executor.list_audit_records()

    assert result.success is False
    assert len(records) == 1
    assert records[0].status == "failed"
    assert "Audit failure" in records[0].error


@pytest.mark.asyncio
async def test_timeout_creates_audit_record():
    import asyncio

    async def slow_handler(arguments):
        await asyncio.sleep(1)
        return ToolResult(success=True, output="ok")

    executor = create_executor(slow_handler)

    result = await executor.execute(
        "audit_test",
        {},
        timeout=0.05,
    )

    records = executor.list_audit_records()

    assert result.success is False
    assert len(records) == 1
    assert records[0].status == "timed_out"


@pytest.mark.asyncio
async def test_invalid_arguments_create_audit_record():
    registry = ToolRegistry()

    registry.register(
        ToolDefinition(
            name="audit_test",
            description="Audit test tool.",
            parameters={
                "type": "object",
                "properties": {
                    "value": {"type": "string"},
                },
                "required": ["value"],
            },
            handler=lambda arguments: ToolResult(
                success=True,
                output="ok",
            ),
        )
    )

    executor = ToolExecutor(registry)

    result = await executor.execute("audit_test", {})

    records = executor.list_audit_records()

    assert result.success is False
    assert len(records) == 1
    assert records[0].status == "failed"
    assert "Missing required argument" in records[0].error


@pytest.mark.asyncio
async def test_unknown_tool_creates_audit_record():
    registry = ToolRegistry()
    executor = ToolExecutor(registry)

    result = await executor.execute("missing_tool", {})

    records = executor.list_audit_records()

    assert result.success is False
    assert len(records) == 1
    assert records[0].tool_name == "missing_tool"
    assert records[0].status == "failed"


def test_clear_audit_records():
    executor = create_executor()

    now = datetime.now(timezone.utc)

    executor.audit_log.append(
        ExecutionRecord(
            execution_id="test",
            tool_name="test",
            started_at=now,
            finished_at=now,
            duration_seconds=0,
            status="succeeded",
        )
    )

    assert len(executor.list_audit_records()) == 1

    executor.clear_audit_records()

    assert executor.list_audit_records() == []


@pytest.mark.asyncio
async def test_multiple_executions_create_separate_records():
    executor = create_executor()

    await executor.execute("audit_test", {})
    await executor.execute("audit_test", {})

    records = executor.list_audit_records()

    assert len(records) == 2
    assert records[0].execution_id != records[1].execution_id


def test_audit_record_to_dict():
    executor = create_executor()

    from datetime import datetime, timezone
    from aether.tools.executor import ExecutionRecord

    now = datetime.now(timezone.utc)

    record = ExecutionRecord(
        execution_id="test-id",
        tool_name="audit_test",
        started_at=now,
        finished_at=now,
        duration_seconds=0.01,
        status="succeeded",
    )

    data = record.to_dict()

    assert data["execution_id"] == "test-id"
    assert data["tool_name"] == "audit_test"
    assert data["status"] == "succeeded"
    assert "started_at" in data
    assert "finished_at" in data
    assert "duration_seconds" in data
