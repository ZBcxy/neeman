
import asyncio

import pytest

from aether.tools.base import ToolDefinition, ToolResult
from aether.tools.registry import ToolRegistry
from aether.tools.executor import ToolExecutor


def create_executor(handler, timeout=1.0):
    registry = ToolRegistry()

    registry.register(
        ToolDefinition(
            name="timeout_test",
            description="Tool timeout test.",
            parameters={
                "type": "object",
                "properties": {},
                "required": [],
            },
            handler=handler,
        )
    )

    return ToolExecutor(
        registry,
        default_timeout=timeout,
    )


@pytest.mark.asyncio
async def test_async_handler_timeout():
    async def slow_handler(arguments):
        await asyncio.sleep(1)
        return ToolResult(success=True, output="finished")

    executor = create_executor(
        slow_handler,
        timeout=0.05,
    )

    result = await executor.execute("timeout_test", {})

    assert result.success is False
    assert "timed out" in result.error


@pytest.mark.asyncio
async def test_async_handler_completes_before_timeout():
    async def fast_handler(arguments):
        await asyncio.sleep(0.01)
        return ToolResult(success=True, output="finished")

    executor = create_executor(
        fast_handler,
        timeout=1.0,
    )

    result = await executor.execute("timeout_test", {})

    assert result.success is True
    assert result.output == "finished"


@pytest.mark.asyncio
async def test_sync_handler_timeout():
    def slow_handler(arguments):
        import time
        time.sleep(0.5)
        return ToolResult(success=True, output="finished")

    executor = create_executor(
        slow_handler,
        timeout=0.05,
    )

    result = await executor.execute("timeout_test", {})

    assert result.success is False
    assert "timed out" in result.error


def test_invalid_default_timeout():
    registry = ToolRegistry()

    with pytest.raises(ValueError):
        ToolExecutor(registry, default_timeout=0)

    with pytest.raises(ValueError):
        ToolExecutor(registry, default_timeout=-1)


@pytest.mark.asyncio
async def test_invalid_execution_timeout():
    async def handler(arguments):
        return ToolResult(success=True, output="ok")

    executor = create_executor(handler)

    result = await executor.execute(
        "timeout_test",
        {},
        timeout=0,
    )

    assert result.success is False
    assert "timeout must be a positive finite number" in result.error
