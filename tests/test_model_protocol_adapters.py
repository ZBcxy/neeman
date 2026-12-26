from types import SimpleNamespace

from aether.config.secrets import SecretManager
from aether.core.runtime import AgentRuntime
from aether.config.settings import ModelSettings
from aether.models import gateway as gateway_module
from aether.models.gateway import ModelGateway


def _clear_model_environment(monkeypatch):
    for key in (
        "AETHER_ADAPTER",
        "AETHER_PROVIDER",
        "AETHER_API_KEY",
        "AETHER_MODEL",
        "AETHER_BASE_URL",
        "AETHER_STRICT_CAPABILITIES",
        "OPENAI_API_KEY",
        "OPENAI_MODEL",
        "OPENAI_BASE_URL",
        "DEEPSEEK_API_KEY",
        "DEEPSEEK_MODEL",
        "DEEPSEEK_BASE_URL",
        "ANTHROPIC_API_KEY",
        "ANTHROPIC_MODEL",
        "ANTHROPIC_BASE_URL",
    ):
        monkeypatch.delenv(key, raising=False)


def test_openai_compatible_adapter_connects_to_local_api_without_key(monkeypatch):
    _clear_model_environment(monkeypatch)
    captured = {}
    monkeypatch.setenv("AETHER_ADAPTER", "openai_compatible")
    monkeypatch.setenv("AETHER_BASE_URL", "http://127.0.0.1:11434/v1")
    monkeypatch.setenv("AETHER_MODEL", "qwen3:latest")

    def make_client(**kwargs):
        captured.update(kwargs)
        return SimpleNamespace()

    monkeypatch.setattr(gateway_module, "AsyncOpenAI", make_client)
    gateway = ModelGateway(
        settings=ModelSettings(adapter="openai_compatible"),
        secret_manager=SecretManager(env_file=None),
    )

    assert gateway.adapter == "openai_compatible"
    assert gateway.model == "qwen3:latest"
    assert captured["base_url"] == "http://127.0.0.1:11434/v1"
    assert captured["api_key"] == "aether-local-no-auth"


def test_openai_compatible_adapter_uses_generic_cloud_credentials(monkeypatch):
    _clear_model_environment(monkeypatch)
    captured = {}
    monkeypatch.setenv("AETHER_ADAPTER", "openai_compatible")
    monkeypatch.setenv("AETHER_API_KEY", "generic-test-key")
    monkeypatch.setenv("AETHER_MODEL", "vendor/model-release-2026")
    monkeypatch.setenv("AETHER_BASE_URL", "https://api.example.test/v1")

    def make_client(**kwargs):
        captured.update(kwargs)
        return SimpleNamespace()

    monkeypatch.setattr(gateway_module, "AsyncOpenAI", make_client)
    gateway = ModelGateway(
        settings=ModelSettings(adapter="openai_compatible"),
        secret_manager=SecretManager(env_file=None),
    )

    assert gateway.model == "vendor/model-release-2026"
    assert captured["api_key"] == "generic-test-key"
    assert captured["base_url"] == "https://api.example.test/v1"


def test_legacy_vendor_names_resolve_to_protocol_adapter(monkeypatch):
    _clear_model_environment(monkeypatch)
    monkeypatch.setenv("AETHER_PROVIDER", "deepseek")
    monkeypatch.setenv("DEEPSEEK_API_KEY", "legacy-test-key")
    monkeypatch.setenv("DEEPSEEK_MODEL", "deepseek-flash")
    monkeypatch.setattr(
        gateway_module,
        "AsyncOpenAI",
        lambda **_kwargs: SimpleNamespace(),
    )

    gateway = ModelGateway(
        settings=ModelSettings(provider="deepseek"),
        secret_manager=SecretManager(env_file=None),
    )

    assert gateway.adapter == "openai_compatible"
    assert gateway.model == "deepseek-flash"


def test_generic_default_adapter_keeps_legacy_openai_credentials(monkeypatch):
    _clear_model_environment(monkeypatch)
    captured = {}
    monkeypatch.setenv("OPENAI_API_KEY", "legacy-openai-key")
    monkeypatch.setenv("OPENAI_MODEL", "legacy-openai-model")

    def make_client(**kwargs):
        captured.update(kwargs)
        return SimpleNamespace()

    monkeypatch.setattr(gateway_module, "AsyncOpenAI", make_client)
    gateway = ModelGateway(
        settings=ModelSettings(),
        secret_manager=SecretManager(env_file=None),
    )

    assert gateway.adapter == "openai_compatible"
    assert gateway.model == "legacy-openai-model"
    assert captured["api_key"] == "legacy-openai-key"


def test_runtime_selects_protocol_adapter_without_vendor_name():
    class GenericModel:
        adapter = "openai_compatible"
        provider = "openai_compatible"

        def get_model_info(self):
            return {
                "provider": self.provider,
                "adapter": self.adapter,
                "model": "arbitrary-model",
            }

        async def close(self):
            return None

    runtime = AgentRuntime(
        model_gateway=GenericModel(),
        secret_manager=SecretManager(env_file=None),
    )
    assert runtime._get_adapter() == "openai_compatible"


def test_runtime_maps_legacy_vendor_provider_to_protocol_adapter():
    class LegacyModel:
        provider = "deepseek"

        def get_model_info(self):
            return {"provider": self.provider, "model": "legacy-model"}

        async def close(self):
            return None

    runtime = AgentRuntime(
        model_gateway=LegacyModel(),
        secret_manager=SecretManager(env_file=None),
    )
    assert runtime._get_adapter() == "openai_compatible"
