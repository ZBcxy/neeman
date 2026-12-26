
import pytest

from aether.tools.base import ToolDefinition, ToolResult
from aether.tools.registry import ToolRegistry


def dummy_handler(arguments):
    return ToolResult(success=True, output="ok")


def create_tool(name="test_tool"):
    return ToolDefinition(
        name=name,
        description="A test tool.",
        parameters={
            "type": "object",
            "properties": {},
            "required": [],
        },
        handler=dummy_handler,
    )


def test_register_tool():
    registry = ToolRegistry()
    tool = create_tool()

    registry.register(tool)

    assert registry.count() == 1
    assert registry.exists("test_tool")
    assert registry.get("test_tool") is tool


def test_register_duplicate_tool():
    registry = ToolRegistry()

    registry.register(create_tool())

    with pytest.raises(ValueError, match="Tool already registered"):
        registry.register(create_tool())


def test_register_invalid_object():
    registry = ToolRegistry()

    with pytest.raises(TypeError, match="Expected a ToolDefinition"):
        registry.register("not a tool")


def test_unregister_existing_tool():
    registry = ToolRegistry()
    registry.register(create_tool())

    result = registry.unregister("test_tool")

    assert result is True
    assert registry.count() == 0
    assert registry.exists("test_tool") is False


def test_unregister_missing_tool():
    registry = ToolRegistry()

    result = registry.unregister("missing_tool")

    assert result is False


def test_get_missing_tool():
    registry = ToolRegistry()

    assert registry.get("missing_tool") is None


def test_require_missing_tool():
    registry = ToolRegistry()

    with pytest.raises(KeyError, match="Tool not found"):
        registry.require("missing_tool")


def test_list_tools_and_names():
    registry = ToolRegistry()

    registry.register(create_tool("tool_a"))
    registry.register(create_tool("tool_b"))

    assert registry.count() == 2
    assert registry.list_names() == ["tool_a", "tool_b"]
    assert len(registry.list_tools()) == 2


def test_clear_registry():
    registry = ToolRegistry()

    registry.register(create_tool("tool_a"))
    registry.register(create_tool("tool_b"))

    registry.clear()

    assert registry.count() == 0
    assert registry.list_names() == []
