
import pytest

from aether.tools.registry import ToolRegistry
from aether.tools.executor import ToolExecutor
from aether.tools.builtin import register_builtin_tools


@pytest.fixture
def executor():
    """创建已注册内置工具的执行器。"""
    registry = ToolRegistry()
    register_builtin_tools(registry)
    return ToolExecutor(registry)


def test_builtin_tools_registration():
    """验证内置工具是否成功注册。"""
    registry = ToolRegistry()
    register_builtin_tools(registry)

    assert registry.count() == 2
    assert registry.exists("calculator")
    assert registry.exists("get_current_time")


@pytest.mark.asyncio
async def test_calculator_add(executor):
    """测试计算器加法。"""
    result = await executor.execute(
        "calculator",
        {
            "a": 100,
            "b": 50,
            "operation": "add",
        },
    )

    assert result.success is True
    assert result.output == 150


@pytest.mark.asyncio
async def test_calculator_multiply(executor):
    """测试计算器乘法。"""
    result = await executor.execute(
        "calculator",
        {
            "a": 12,
            "b": 8,
            "operation": "multiply",
        },
    )

    assert result.success is True
    assert result.output == 96


@pytest.mark.asyncio
async def test_calculator_divide_by_zero(executor):
    """测试除零保护。"""
    result = await executor.execute(
        "calculator",
        {
            "a": 10,
            "b": 0,
            "operation": "divide",
        },
    )

    assert result.success is False
    assert result.error == "Cannot divide by zero."


@pytest.mark.asyncio
async def test_calculator_missing_argument(executor):
    """测试缺少必填参数。"""
    result = await executor.execute(
        "calculator",
        {
            "a": 10,
            "b": 5,
        },
    )

    assert result.success is False
    assert "Missing required argument" in result.error


@pytest.mark.asyncio
async def test_unknown_tool(executor):
    """测试执行不存在的工具。"""
    result = await executor.execute("unknown_tool", {})

    assert result.success is False
    assert "Tool not found" in result.error


@pytest.mark.asyncio
async def test_get_current_time(executor):
    """测试获取当前时间。"""
    result = await executor.execute(
        "get_current_time",
        {},
    )

    assert result.success is True
    assert "local_time" in result.output
    assert "utc_time" in result.output
    assert "timezone" in result.output
