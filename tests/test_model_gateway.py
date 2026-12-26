from types import SimpleNamespace

import pytest

from aether.config.secrets import SecretManager
from aether.config.settings import ModelSettings
from aether.models import gateway as gateway_module
from aether.models.gateway import ModelGateway


def _tool_definition():
    return {
        "name": "echo",
        "description": "Echo a value",
        "parameters": {
            "type": "object",
            "properties": {"value": {"type": "string"}},
            "required": ["value"],
            "additionalProperties": False,
        },
    }


@pytest.mark.asyncio
async def test_openai_gateway_normalizes_tool_calls_and_uses_settings(monkeypatch):
    captured = {}

    async def create(**kwargs):
        captured.update(kwargs)
        function = SimpleNamespace(
            name="echo",
            arguments='{"value":"hello"}',
        )
        call = SimpleNamespace(id="call-openai", function=function)
        message = SimpleNamespace(
            content="Using tool",
            tool_calls=[call],
        )
        choice = SimpleNamespace(
            message=message,
            finish_reason="tool_calls",
        )
        return SimpleNamespace(choices=[choice])

    client = SimpleNamespace(
        chat=SimpleNamespace(
            completions=SimpleNamespace(create=create)
        )
    )
    monkeypatch.delenv("AETHER_ADAPTER", raising=False)
    monkeypatch.delenv("AETHER_PROVIDER", raising=False)
    monkeypatch.setenv("OPENAI_API_KEY", "openai-test-key")
    monkeypatch.setattr(
        gateway_module,
        "AsyncOpenAI",
        lambda **_kwargs: client,
    )

    gateway = ModelGateway(
        settings=ModelSettings(
            provider="openai",
            model="openai-test-model",
            temperature=0.2,
            max_tokens=777,
        ),
        secret_manager=SecretManager(env_file=None),
    )

    turn = await gateway.generate_turn(
        messages=[{"role": "user", "content": "run"}],
        tools=[_tool_definition()],
    )

    assert turn.content == "Using tool"
    assert turn.tool_calls[0].call_id == "call-openai"
    assert turn.tool_calls[0].name == "echo"
    assert turn.tool_calls[0].arguments == {"value": "hello"}
    assert captured["model"] == "openai-test-model"
    assert captured["max_tokens"] == 777
    assert captured["temperature"] == 0.2


@pytest.mark.asyncio
async def test_anthropic_gateway_normalizes_text_and_tool_use(monkeypatch):
    async def create(**_kwargs):
        return SimpleNamespace(
            content=[
                SimpleNamespace(type="text", text="hello"),
                SimpleNamespace(
                    type="tool_use",
                    id="call-anthropic",
                    name="echo",
                    input={"value": "world"},
                ),
            ],
            stop_reason="tool_use",
        )

    client = SimpleNamespace(
        messages=SimpleNamespace(create=create)
    )
    monkeypatch.delenv("AETHER_ADAPTER", raising=False)
    monkeypatch.setenv("AETHER_PROVIDER", "anthropic")
    monkeypatch.setenv("ANTHROPIC_API_KEY", "anthropic-test-key")
    monkeypatch.setattr(
        gateway_module,
        "AsyncAnthropic",
        lambda **_kwargs: client,
    )

    gateway = ModelGateway(
        settings=ModelSettings(
            provider="anthropic",
            model="anthropic-test-model",
            temperature=0.3,
            max_tokens=333,
        ),
        secret_manager=SecretManager(env_file=None),
    )

    turn = await gateway.generate_turn(
        messages=[
            {"role": "system", "content": "system"},
            {"role": "user", "content": "run"},
        ],
        tools=[_tool_definition()],
    )

    assert turn.content == "hello"
    assert turn.tool_calls[0].call_id == "call-anthropic"
    assert turn.tool_calls[0].arguments == {"value": "world"}
    assert turn.finish_reason == "tool_calls"


def test_gateway_rejects_duplicate_tool_definitions():
    definition = _tool_definition()
    with pytest.raises(ValueError, match="Duplicate"):
        ModelGateway._validate_tool_definitions(
            [definition, definition]
        )


def test_gateway_rejects_non_dictionary_parameters():
    with pytest.raises(TypeError, match="dictionary"):
        ModelGateway._validate_tool_definitions(
            [{
                "name": "bad",
                "description": "bad schema",
                "parameters": [],
            }]
        )


@pytest.mark.asyncio
async def test_gateway_rejects_invalid_request_token_limit(monkeypatch):
    monkeypatch.delenv("AETHER_ADAPTER", raising=False)
    monkeypatch.delenv("AETHER_PROVIDER", raising=False)
    monkeypatch.setenv("OPENAI_API_KEY", "openai-test-key")
    monkeypatch.setattr(
        gateway_module,
        "AsyncOpenAI",
        lambda **_kwargs: SimpleNamespace(),
    )
    gateway = ModelGateway(
        settings=ModelSettings(provider="openai"),
        secret_manager=SecretManager(env_file=None),
    )

    with pytest.raises(ValueError, match="positive integer"):
        await gateway.generate_turn(messages=[], max_tokens=0)


def test_gateway_rejects_invalid_json_schemas():
    with pytest.raises(ValueError, match="Invalid JSON Schema"):
        ModelGateway._validate_tool_definitions(
            [{
                "name": "bad",
                "description": "invalid schema",
                "parameters": {"type": "not-a-json-schema-type"},
            }]
        )
