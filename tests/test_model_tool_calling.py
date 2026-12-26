
from types import SimpleNamespace

import pytest

from aether.models.gateway import ModelGateway
from aether.tools.protocol import AssistantTurn, ToolCallStatus


def make_gateway(provider: str, response):
    gateway = ModelGateway.__new__(ModelGateway)
    gateway.provider = provider
    gateway.model = "mock-model"
    gateway.temperature = 0.7
    gateway.max_tokens = 4096

    if provider in ("openai", "deepseek"):
        gateway.client = SimpleNamespace(
            chat=SimpleNamespace(
                completions=SimpleNamespace(
                    create=response
                )
            )
        )
    else:
        gateway.client = SimpleNamespace(
            messages=SimpleNamespace(
                create=response
            )
        )

    return gateway


@pytest.mark.asyncio
async def test_openai_tool_call_response():
    async def mock_create(**kwargs):
        assert kwargs["tools"][0]["function"]["name"] == "calculator"
        assert kwargs["tool_choice"] == "auto"

        return SimpleNamespace(
            choices=[
                SimpleNamespace(
                    message=SimpleNamespace(
                        content="I will calculate this.",
                        tool_calls=[
                            SimpleNamespace(
                                id="call_openai_001",
                                function=SimpleNamespace(
                                    name="calculator",
                                    arguments='{"a": 10, "b": 20, "operation": "add"}',
                                ),
                            )
                        ],
                    ),
                    finish_reason="tool_calls",
                )
            ]
        )

    gateway = make_gateway("openai", mock_create)

    turn = await gateway.generate_turn(
        messages=[{"role": "user", "content": "Calculate 10 + 20"}],
        tools=[
            {
                "name": "calculator",
                "description": "Perform calculations",
                "parameters": {
                    "type": "object",
                    "properties": {},
                },
            }
        ],
    )

    assert isinstance(turn, AssistantTurn)
    assert turn.content == "I will calculate this."
    assert turn.has_tool_calls is True
    assert turn.tool_calls[0].call_id == "call_openai_001"
    assert turn.tool_calls[0].name == "calculator"
    assert turn.tool_calls[0].arguments["a"] == 10


@pytest.mark.asyncio
async def test_deepseek_uses_openai_compatible_adapter():
    async def mock_create(**kwargs):
        return SimpleNamespace(
            choices=[
                SimpleNamespace(
                    message=SimpleNamespace(
                        content=None,
                        tool_calls=[
                            SimpleNamespace(
                                id="call_deepseek_001",
                                function=SimpleNamespace(
                                    name="get_current_time",
                                    arguments="{}",
                                ),
                            )
                        ],
                    ),
                    finish_reason="tool_calls",
                )
            ]
        )

    gateway = make_gateway("deepseek", mock_create)

    turn = await gateway.generate_turn(
        messages=[{"role": "user", "content": "What time is it?"}],
        tools=[
            {
                "name": "get_current_time",
                "description": "Get current time",
                "parameters": {
                    "type": "object",
                    "properties": {},
                },
            }
        ],
    )

    assert turn.has_tool_calls is True
    assert turn.tool_calls[0].name == "get_current_time"


@pytest.mark.asyncio
async def test_openai_text_only_response():
    async def mock_create(**kwargs):
        assert "tools" not in kwargs

        return SimpleNamespace(
            choices=[
                SimpleNamespace(
                    message=SimpleNamespace(
                        content="Hello from the model.",
                        tool_calls=None,
                    ),
                    finish_reason="stop",
                )
            ]
        )

    gateway = make_gateway("openai", mock_create)

    turn = await gateway.generate_turn(
        messages=[{"role": "user", "content": "Hello"}]
    )

    assert turn.content == "Hello from the model."
    assert turn.has_tool_calls is False
    assert turn.finish_reason == "stop"


@pytest.mark.asyncio
async def test_openai_rejects_invalid_tool_arguments():
    async def mock_create(**kwargs):
        return SimpleNamespace(
            choices=[
                SimpleNamespace(
                    message=SimpleNamespace(
                        content=None,
                        tool_calls=[
                            SimpleNamespace(
                                id="call_invalid",
                                function=SimpleNamespace(
                                    name="calculator",
                                    arguments="{invalid json",
                                ),
                            )
                        ],
                    ),
                    finish_reason="tool_calls",
                )
            ]
        )

    gateway = make_gateway("openai", mock_create)

    with pytest.raises(ValueError, match="invalid JSON"):
        await gateway.generate_turn(
            messages=[{"role": "user", "content": "Calculate"}]
        )


@pytest.mark.asyncio
async def test_anthropic_tool_use_response():
    async def mock_create(**kwargs):
        assert kwargs["tools"][0]["name"] == "calculator"
        assert "input_schema" in kwargs["tools"][0]

        return SimpleNamespace(
            content=[
                SimpleNamespace(
                    type="text",
                    text="I will calculate this.",
                ),
                SimpleNamespace(
                    type="tool_use",
                    id="toolu_anthropic_001",
                    name="calculator",
                    input={
                        "a": 10,
                        "b": 20,
                        "operation": "add",
                    },
                ),
            ],
            stop_reason="tool_use",
        )

    gateway = make_gateway("anthropic", mock_create)

    turn = await gateway.generate_turn(
        messages=[
            {"role": "system", "content": "You are Aether."},
            {"role": "user", "content": "Calculate 10 + 20"},
        ],
        tools=[
            {
                "name": "calculator",
                "description": "Perform calculations",
                "parameters": {
                    "type": "object",
                    "properties": {},
                },
            }
        ],
    )

    assert turn.content == "I will calculate this."
    assert turn.has_tool_calls is True
    assert turn.tool_calls[0].call_id == "toolu_anthropic_001"
    assert turn.tool_calls[0].arguments["b"] == 20
    assert turn.finish_reason == "tool_calls"


@pytest.mark.asyncio
async def test_anthropic_text_only_response():
    async def mock_create(**kwargs):
        return SimpleNamespace(
            content=[
                SimpleNamespace(
                    type="text",
                    text="Hello from Anthropic.",
                )
            ],
            stop_reason="end_turn",
        )

    gateway = make_gateway("anthropic", mock_create)

    turn = await gateway.generate_turn(
        messages=[{"role": "user", "content": "Hello"}]
    )

    assert turn.content == "Hello from Anthropic."
    assert turn.has_tool_calls is False
    assert turn.finish_reason == "end_turn"


def test_tool_definition_validation_rejects_duplicate_names():
    tools = [
        {
            "name": "calculator",
            "description": "First definition",
            "parameters": {"type": "object"},
        },
        {
            "name": "calculator",
            "description": "Second definition",
            "parameters": {"type": "object"},
        },
    ]

    with pytest.raises(ValueError, match="Duplicate"):
        ModelGateway._validate_tool_definitions(tools)


def test_tool_definition_validation_rejects_invalid_parameters():
    tools = [
        {
            "name": "calculator",
            "description": "Calculate",
            "parameters": [],
        }
    ]

    with pytest.raises(TypeError):
        ModelGateway._validate_tool_definitions(tools)
