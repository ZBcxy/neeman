
import pytest

from aether.tools.base import ToolDefinition, ToolResult
from aether.tools.registry import ToolRegistry
from aether.tools.executor import ToolExecutor


def create_executor(schema):
    """根据指定 JSON Schema 创建测试执行器。"""

    def handler(arguments):
        return ToolResult(
            success=True,
            output=arguments,
        )

    registry = ToolRegistry()

    registry.register(
        ToolDefinition(
            name="schema_test",
            description="JSON Schema test tool.",
            parameters=schema,
            handler=handler,
        )
    )

    return ToolExecutor(registry)


@pytest.mark.asyncio
async def test_schema_valid_string():
    executor = create_executor({
        "type": "object",
        "properties": {
            "name": {"type": "string"},
        },
        "required": ["name"],
        "additionalProperties": False,
    })

    result = await executor.execute(
        "schema_test",
        {"name": "Aether"},
    )

    assert result.success is True


@pytest.mark.asyncio
async def test_schema_rejects_wrong_type():
    executor = create_executor({
        "type": "object",
        "properties": {
            "age": {"type": "integer"},
        },
        "required": ["age"],
    })

    result = await executor.execute(
        "schema_test",
        {"age": "twenty"},
    )

    assert result.success is False
    assert "Invalid argument" in result.error


@pytest.mark.asyncio
async def test_schema_rejects_invalid_enum():
    executor = create_executor({
        "type": "object",
        "properties": {
            "operation": {
                "type": "string",
                "enum": ["add", "subtract"],
            },
        },
        "required": ["operation"],
    })

    result = await executor.execute(
        "schema_test",
        {"operation": "delete"},
    )

    assert result.success is False
    assert "Invalid argument" in result.error


@pytest.mark.asyncio
async def test_schema_accepts_valid_enum():
    executor = create_executor({
        "type": "object",
        "properties": {
            "operation": {
                "type": "string",
                "enum": ["add", "subtract"],
            },
        },
        "required": ["operation"],
    })

    result = await executor.execute(
        "schema_test",
        {"operation": "add"},
    )

    assert result.success is True


@pytest.mark.asyncio
async def test_schema_rejects_number_below_minimum():
    executor = create_executor({
        "type": "object",
        "properties": {
            "value": {
                "type": "number",
                "minimum": 1,
            },
        },
        "required": ["value"],
    })

    result = await executor.execute(
        "schema_test",
        {"value": 0},
    )

    assert result.success is False
    assert "Invalid argument" in result.error


@pytest.mark.asyncio
async def test_schema_rejects_number_above_maximum():
    executor = create_executor({
        "type": "object",
        "properties": {
            "value": {
                "type": "number",
                "maximum": 100,
            },
        },
        "required": ["value"],
    })

    result = await executor.execute(
        "schema_test",
        {"value": 101},
    )

    assert result.success is False
    assert "Invalid argument" in result.error


@pytest.mark.asyncio
async def test_schema_rejects_short_string():
    executor = create_executor({
        "type": "object",
        "properties": {
            "name": {
                "type": "string",
                "minLength": 3,
            },
        },
        "required": ["name"],
    })

    result = await executor.execute(
        "schema_test",
        {"name": "AI"},
    )

    assert result.success is False
    assert "Invalid argument" in result.error


@pytest.mark.asyncio
async def test_schema_rejects_long_string():
    executor = create_executor({
        "type": "object",
        "properties": {
            "name": {
                "type": "string",
                "maxLength": 5,
            },
        },
        "required": ["name"],
    })

    result = await executor.execute(
        "schema_test",
        {"name": "AetherAgent"},
    )

    assert result.success is False
    assert "Invalid argument" in result.error


@pytest.mark.asyncio
async def test_schema_valid_nested_object():
    executor = create_executor({
        "type": "object",
        "properties": {
            "user": {
                "type": "object",
                "properties": {
                    "name": {"type": "string"},
                    "age": {"type": "integer"},
                },
                "required": ["name", "age"],
                "additionalProperties": False,
            },
        },
        "required": ["user"],
    })

    result = await executor.execute(
        "schema_test",
        {
            "user": {
                "name": "Aether",
                "age": 1,
            },
        },
    )

    assert result.success is True


@pytest.mark.asyncio
async def test_schema_rejects_invalid_nested_object():
    executor = create_executor({
        "type": "object",
        "properties": {
            "user": {
                "type": "object",
                "properties": {
                    "age": {"type": "integer"},
                },
                "required": ["age"],
            },
        },
        "required": ["user"],
    })

    result = await executor.execute(
        "schema_test",
        {
            "user": {
                "age": "one",
            },
        },
    )

    assert result.success is False
    assert "Invalid argument" in result.error


@pytest.mark.asyncio
async def test_schema_valid_array():
    executor = create_executor({
        "type": "object",
        "properties": {
            "numbers": {
                "type": "array",
                "items": {"type": "integer"},
                "minItems": 2,
            },
        },
        "required": ["numbers"],
    })

    result = await executor.execute(
        "schema_test",
        {"numbers": [1, 2, 3]},
    )

    assert result.success is True


@pytest.mark.asyncio
async def test_schema_rejects_invalid_array_item():
    executor = create_executor({
        "type": "object",
        "properties": {
            "numbers": {
                "type": "array",
                "items": {"type": "integer"},
            },
        },
        "required": ["numbers"],
    })

    result = await executor.execute(
        "schema_test",
        {"numbers": [1, "two", 3]},
    )

    assert result.success is False
    assert "Invalid argument" in result.error


@pytest.mark.asyncio
async def test_schema_rejects_additional_properties():
    executor = create_executor({
        "type": "object",
        "properties": {
            "name": {"type": "string"},
        },
        "required": ["name"],
        "additionalProperties": False,
    })

    result = await executor.execute(
        "schema_test",
        {
            "name": "Aether",
            "unexpected": True,
        },
    )

    assert result.success is False
    assert "Unknown argument" in result.error


def test_schema_rejects_invalid_schema_definition():
    executor = create_executor({
        "type": "object",
        "properties": {
            "age": {
                "type": "unknown_type",
            },
        },
    })

    with pytest.raises(
        ValueError,
        match="Invalid JSON Schema",
    ):
        executor._validate_arguments(
            executor.registry.require("schema_test").parameters,
            {},
        )
