from types import SimpleNamespace

import pytest

from aether.config.secrets import SecretManager
from aether.config.settings import ModelSettings
from aether.models import gateway as gateway_module
from aether.models.capabilities import (
    CapabilityError,
    build_capability_report,
    require_capability,
)
from aether.models.gateway import ModelGateway


def test_protocol_support_is_not_misreported_as_model_verification():
    report = build_capability_report("openai_compatible", "arbitrary-model")
    payload = report.as_dict()

    assert payload["capabilities"]["tool_calling"]["protocol"] == "supported"
    assert payload["capabilities"]["tool_calling"]["model"] == "unknown"
    assert payload["capabilities"]["tool_calling"]["status"] == "unknown"
    require_capability(report, "tool_calling")


def test_explicit_model_capability_false_fails_closed():
    report = build_capability_report(
        "openai_compatible",
        "model-without-tools",
        overrides={"tool_calling": False},
    )
    with pytest.raises(CapabilityError, match="declares it unsupported"):
        require_capability(report, "tool_calling")


def test_strict_mode_requires_explicit_capability_declaration():
    report = build_capability_report(
        "openai_compatible",
        "unknown-model",
        strict=True,
    )
    with pytest.raises(CapabilityError, match="explicit true declaration"):
        require_capability(report, "tool_calling")


def test_protocol_rejects_capability_it_does_not_implement():
    report = build_capability_report("anthropic", "claude-custom")
    with pytest.raises(CapabilityError, match="does not implement"):
        require_capability(report, "structured_output")


def test_model_gateway_exposes_capability_report(monkeypatch):
    monkeypatch.setenv("AETHER_ADAPTER", "openai_compatible")
    monkeypatch.setenv("AETHER_API_KEY", "generic-secret")
    monkeypatch.setenv("AETHER_MODEL", "org/model-without-tool-support")
    monkeypatch.setattr(
        gateway_module,
        "AsyncOpenAI",
        lambda **_kwargs: SimpleNamespace(),
    )
    gateway = ModelGateway(
        settings=ModelSettings(
            capabilities={"tool_calling": False},
        ),
        secret_manager=SecretManager(env_file=None),
    )
    report = gateway.get_capabilities()
    assert report["adapter"] == "openai_compatible"
    assert report["model"] == "org/model-without-tool-support"
    assert report["capabilities"]["tool_calling"]["status"] == "unsupported"


@pytest.mark.asyncio
async def test_structured_output_uses_json_schema_and_validates_response(monkeypatch):
    captured = {}

    async def create(**kwargs):
        captured.update(kwargs)
        return SimpleNamespace(
            choices=[
                SimpleNamespace(
                    message=SimpleNamespace(content='{"answer": 42}')
                )
            ]
        )

    client = SimpleNamespace(
        chat=SimpleNamespace(completions=SimpleNamespace(create=create))
    )
    monkeypatch.setenv("AETHER_ADAPTER", "openai_compatible")
    monkeypatch.setenv("AETHER_API_KEY", "generic-secret")
    monkeypatch.setenv("AETHER_MODEL", "org/any-model-id")
    monkeypatch.setattr(gateway_module, "AsyncOpenAI", lambda **_kwargs: client)
    gateway = ModelGateway(
        settings=ModelSettings(),
        secret_manager=SecretManager(env_file=None),
    )

    result = await gateway.generate_structured(
        messages=[{"role": "user", "content": "answer"}],
        schema={
            "type": "object",
            "properties": {"answer": {"type": "integer"}},
            "required": ["answer"],
            "additionalProperties": False,
        },
        name="answer_result",
    )

    assert result == {"answer": 42}
    assert captured["response_format"]["type"] == "json_schema"
    assert captured["response_format"]["json_schema"]["name"] == "answer_result"


@pytest.mark.asyncio
async def test_structured_output_rejects_invalid_model_json(monkeypatch):
    async def create(**_kwargs):
        return SimpleNamespace(
            choices=[SimpleNamespace(message=SimpleNamespace(content="not-json"))]
        )

    client = SimpleNamespace(
        chat=SimpleNamespace(completions=SimpleNamespace(create=create))
    )
    monkeypatch.setenv("AETHER_ADAPTER", "openai_compatible")
    monkeypatch.setenv("AETHER_API_KEY", "generic-secret")
    monkeypatch.setattr(gateway_module, "AsyncOpenAI", lambda **_kwargs: client)
    gateway = ModelGateway(
        settings=ModelSettings(),
        secret_manager=SecretManager(env_file=None),
    )

    with pytest.raises(ValueError, match="invalid JSON"):
        await gateway.generate_structured(
            messages=[],
            schema={"type": "object"},
        )



@pytest.mark.asyncio
async def test_declared_unsupported_capability_is_rejected_before_provider_request(monkeypatch):
    captured = {"calls": 0}

    async def create(**_kwargs):
        captured["calls"] += 1
        raise AssertionError("provider must not be called")

    client = SimpleNamespace(
        chat=SimpleNamespace(completions=SimpleNamespace(create=create))
    )
    monkeypatch.setenv("AETHER_ADAPTER", "openai_compatible")
    monkeypatch.setenv("AETHER_API_KEY", "generic-secret")
    monkeypatch.setattr(gateway_module, "AsyncOpenAI", lambda **_kwargs: client)
    gateway = ModelGateway(
        settings=ModelSettings(capabilities={"tool_calling": False}),
        secret_manager=SecretManager(env_file=None),
    )

    with pytest.raises(CapabilityError, match="declares it unsupported"):
        await gateway.generate_turn(
            messages=[],
            tools=[{
                "name": "local_tool",
                "description": "A test tool",
                "parameters": {"type": "object", "properties": {}},
            }],
        )
    assert captured["calls"] == 0


def test_settings_reject_unknown_or_non_boolean_capability_overrides():
    with pytest.raises(ValueError, match="Unknown model capabilities"):
        ModelSettings(capabilities={"image_generation": True})
    with pytest.raises(TypeError, match="must be booleans"):
        ModelSettings(capabilities={"tool_calling": "yes"})


def test_settings_validate_strict_capability_flag():
    with pytest.raises(TypeError, match="strict_capabilities"):
        ModelSettings(strict_capabilities="true")


def test_generic_api_key_is_in_secret_redaction_snapshot(monkeypatch):
    monkeypatch.setenv("AETHER_API_KEY", "generic-secret-value")
    manager = SecretManager(env_file=None)
    assert "generic-secret-value" in manager.get_secrets()


def test_legacy_model_settings_positional_arguments_remain_compatible():
    settings = ModelSettings("deepseek", "legacy-model-id", 0.2, 1024, 30.0)
    assert settings.provider == "deepseek"
    assert settings.model == "legacy-model-id"
    assert settings.adapter is None
