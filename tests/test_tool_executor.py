
import pytest

from aether.tools.base import ToolDefinition, ToolResult
from aether.tools.registry import ToolRegistry
from aether.tools.executor import ToolExecutor


def create_tool(
    name="test_tool",
    handler=None,
    parameters=None,
):
    """创建测试工具。"""

    if handler is None:
        handler = lambda arguments: ToolResult(
            success=True,
            output="ok",
        )

    if parameters is None:
        parameters = {
            "type": "object",
            "properties": {
                "value": {
                    "type": "string",
                },
            },
            "required": ["value"],
            "additionalProperties": False,
        }

    return ToolDefinition(
        name=name,
        description="A test tool.",
        parameters=parameters,
        handler=handler,
    )


@pytest.fixture
def executor():
    """创建包含测试工具的执行器。"""

    registry = ToolRegistry()
    registry.register(create_tool())

    return ToolExecutor(registry)


@pytest.mark.asyncio
async def test_execute_sync_handler(executor):
    """测试执行同步 Handler。"""

    result = await executor.execute(
        "test_tool",
        {"value": "hello"},
    )

    assert result.success is True
    assert result.output == "ok"


@pytest.mark.asyncio
async def test_execute_async_handler():
    """测试执行异步 Handler。"""

    async def async_handler(arguments):
        return ToolResult(
            success=True,
            output=arguments["value"].upper(),
        )

    registry = ToolRegistry()
    registry.register(
        create_tool(handler=async_handler)
    )

    executor = ToolExecutor(registry)

    result = await executor.execute(
        "test_tool",
        {"value": "hello"},
    )

    assert result.success is True
    assert result.output == "HELLO"


@pytest.mark.asyncio
async def test_missing_required_argument(executor):
    """测试缺少必填参数。"""

    result = await executor.execute(
        "test_tool",
        {},
    )

    assert result.success is False
    assert "Missing required argument" in result.error


@pytest.mark.asyncio
async def test_unknown_argument(executor):
    """测试传入未定义参数。"""

    result = await executor.execute(
        "test_tool",
        {
            "value": "hello",
            "unknown": "data",
        },
    )

    assert result.success is False
    assert "Unknown argument" in result.error


@pytest.mark.asyncio
async def test_arguments_must_be_dictionary(executor):
    """测试参数必须是字典。"""

    result = await executor.execute(
        "test_tool",
        ["hello"],
    )

    assert result.success is False
    assert "Tool arguments must be a dictionary" in result.error


@pytest.mark.asyncio
async def test_none_arguments_become_empty_dictionary(executor):
    """测试 None 参数会被转换为空字典。"""

    result = await executor.execute(
        "test_tool",
        None,
    )

    assert result.success is False
    assert "Missing required argument" in result.error


@pytest.mark.asyncio
async def test_unknown_tool():
    """测试执行不存在的工具。"""

    registry = ToolRegistry()
    executor = ToolExecutor(registry)

    result = await executor.execute(
        "missing_tool",
        {},
    )

    assert result.success is False
    assert "Tool not found" in result.error


@pytest.mark.asyncio
async def test_handler_exception():
    """测试 Handler 抛出异常时的处理。"""

    def failing_handler(arguments):
        raise RuntimeError("Test failure")

    registry = ToolRegistry()
    registry.register(
        create_tool(handler=failing_handler)
    )

    executor = ToolExecutor(registry)

    result = await executor.execute(
        "test_tool",
        {"value": "hello"},
    )

    assert result.success is False
    assert "RuntimeError" in result.error
    assert "Test failure" in result.error


@pytest.mark.asyncio
async def test_invalid_handler_return_type():
    """测试 Handler 返回非 ToolResult 对象。"""

    def invalid_handler(arguments):
        return "invalid result"

    registry = ToolRegistry()
    registry.register(
        create_tool(handler=invalid_handler)
    )

    executor = ToolExecutor(registry)

    result = await executor.execute(
        "test_tool",
        {"value": "hello"},
    )

    assert result.success is False
    assert "Tool handler must return ToolResult" in result.error


def test_invalid_schema_properties():
    """测试 properties 不是字典时的处理。"""

    registry = ToolRegistry()
    registry.register(
        create_tool(
            parameters={
                "type": "object",
                "properties": [],
                "required": [],
            }
        )
    )

    executor = ToolExecutor(registry)

    with pytest.raises(
        ValueError,
        match="properties must be an object",
    ):
        executor._validate_arguments(
            {
                "type": "object",
                "properties": [],
                "required": [],
            },
            {},
        )


def test_invalid_schema_required():
    """测试 required 不是列表时的处理。"""

    with pytest.raises(
        ValueError,
        match="required must be a list",
    ):
        ToolExecutor._validate_arguments(
            {
                "type": "object",
                "properties": {},
                "required": "value",
            },
            {},
        )
