
import pytest

from aether.config.settings import (
    AppSettings,
    ModelSettings,
    RuntimeSettings,
    SecuritySettings,
    StorageSettings,
    Settings,
)


def test_default_settings():
    settings = Settings()

    assert settings.app.name == "Aether Agent"
    assert settings.model.provider == "openai"
    assert settings.model.temperature == 0.7
    assert settings.runtime.max_tool_rounds == 8
    assert settings.runtime.planning_enabled is True
    assert settings.runtime.max_plan_steps == 12
    assert settings.runtime.max_replans == 2
    assert settings.security.default_tool_permission == "require_approval"
    assert settings.storage.database == "data/aether.db"


def test_model_settings_accept_supported_providers():
    for provider in ("openai", "anthropic", "deepseek"):
        settings = ModelSettings(provider=provider)
        assert settings.provider == provider


@pytest.mark.parametrize(
    "provider",
    ["unknown", "", "ollama"],
)
def test_model_settings_reject_unsupported_provider(provider):
    with pytest.raises(ValueError):
        ModelSettings(provider=provider)


@pytest.mark.parametrize(
    "temperature",
    [-0.1, 2.1],
)
def test_model_settings_reject_invalid_temperature(temperature):
    with pytest.raises(ValueError):
        ModelSettings(temperature=temperature)


def test_model_settings_reject_boolean_temperature():
    with pytest.raises(TypeError):
        ModelSettings(temperature=True)


@pytest.mark.parametrize(
    "max_tokens",
    [0, -1, 1.5, True],
)
def test_model_settings_reject_invalid_max_tokens(max_tokens):
    with pytest.raises(ValueError):
        ModelSettings(max_tokens=max_tokens)


@pytest.mark.parametrize(
    "timeout",
    [0, -1, True],
)
def test_model_settings_reject_invalid_timeout(timeout):
    with pytest.raises(ValueError):
        ModelSettings(timeout=timeout)


def test_runtime_settings_reject_invalid_rounds():
    with pytest.raises(ValueError):
        RuntimeSettings(max_tool_rounds=0)


def test_runtime_settings_reject_non_boolean_stream():
    with pytest.raises(TypeError):
        RuntimeSettings(stream="true")


@pytest.mark.parametrize(
    "permission",
    ["allow", "require_approval", "deny"],
)
def test_security_settings_accept_valid_permissions(permission):
    settings = SecuritySettings(
        default_tool_permission=permission
    )

    assert settings.default_tool_permission == permission


def test_security_settings_reject_invalid_permission():
    with pytest.raises(ValueError):
        SecuritySettings(default_tool_permission="unknown")


def test_security_settings_reject_duplicate_tools():
    with pytest.raises(ValueError):
        SecuritySettings(
            approval_required_tools=[
                "calculator",
                "calculator",
            ]
        )


def test_storage_settings_reject_empty_database_path():
    with pytest.raises(ValueError):
        StorageSettings(database="")


def test_app_settings_reject_invalid_environment():
    with pytest.raises(ValueError):
        AppSettings(environment="unknown")


def test_settings_from_dict():
    settings = Settings.from_dict({
        "model": {
            "provider": "deepseek",
            "model": "deepseek-chat",
        }
    })

    assert settings.model.provider == "deepseek"
    assert settings.model.model == "deepseek-chat"

    # 未指定的配置应使用默认值。
    assert settings.runtime.max_tool_rounds == 8
    assert settings.app.name == "Aether Agent"


def test_settings_to_dict():
    settings = Settings()

    data = settings.to_dict()

    assert isinstance(data, dict)
    assert "app" in data
    assert "model" in data
    assert "runtime" in data
    assert "security" in data
    assert "storage" in data


def test_settings_reject_unknown_section():
    with pytest.raises(ValueError):
        Settings.from_dict({
            "unknown": {}
        })


def test_settings_reject_unknown_field():
    with pytest.raises(ValueError):
        Settings.from_dict({
            "model": {
                "unknown_field": "value"
            }
        })


def test_settings_reject_non_dictionary_section():
    with pytest.raises(TypeError):
        Settings.from_dict({
            "model": "deepseek"
        })

@pytest.mark.parametrize(
    "data",
    [
        {"model": {"api_key": "test-secret"}},
        {"model": {"secret_key": "test-secret"}},
        {"model": {"access_token": "test-token"}},
        {"model": {"password": "test-password"}},
        {"model": {"nested": {"client_secret": "test-secret"}}},
    ],
)
def test_settings_reject_sensitive_fields(data):
    with pytest.raises(ValueError, match="Sensitive configuration"):
        Settings.from_dict(data)


def test_settings_to_dict_checks_sensitive_fields():
    settings = Settings()

    # 模拟程序运行期间意外添加敏感属性。
    settings.model.__dict__["api_key"] = "test-secret"

    with pytest.raises(ValueError, match="Sensitive configuration"):
        settings.to_dict()



def test_subscribe_receives_initial_secret_snapshot(monkeypatch):
    from aether.config.secrets import SecretManager

    monkeypatch.setenv("OPENAI_API_KEY", "initial-secret")

    manager = SecretManager(env_file=None)
    received = []

    manager.subscribe(received.append)

    assert len(received) == 1
    assert "initial-secret" in received[0]


def test_subscriber_notified_after_set_secret():
    from aether.config.secrets import SecretManager

    manager = SecretManager(env_file=None)
    received = []

    unsubscribe = manager.subscribe(received.append)

    try:
        manager.set_secret(
            "AETHER_TEST_SECRET",
            "new-secret",
        )

        assert len(received) == 2
        assert "new-secret" in received[-1]
    finally:
        unsubscribe()
        manager.remove_secret("AETHER_TEST_SECRET")


def test_subscriber_notified_after_secret_update():
    from aether.config.secrets import SecretManager

    manager = SecretManager(env_file=None)
    received = []

    unsubscribe = manager.subscribe(received.append)

    try:
        manager.set_secret(
            "AETHER_TEST_SECRET",
            "old-secret",
        )

        manager.set_secret(
            "AETHER_TEST_SECRET",
            "new-secret",
        )

        assert "old-secret" in received[-2]
        assert "new-secret" in received[-1]
        assert "old-secret" not in received[-1]
    finally:
        unsubscribe()
        manager.remove_secret("AETHER_TEST_SECRET")


def test_subscriber_notified_after_remove_secret():
    from aether.config.secrets import SecretManager

    manager = SecretManager(env_file=None)
    received = []

    unsubscribe = manager.subscribe(received.append)

    try:
        manager.set_secret(
            "AETHER_TEST_SECRET",
            "remove-me",
        )

        manager.remove_secret("AETHER_TEST_SECRET")

        assert "remove-me" not in received[-1]
    finally:
        unsubscribe()
        manager.remove_secret("AETHER_TEST_SECRET")


def test_reload_notifies_subscribers(tmp_path, monkeypatch):
    from aether.config.secrets import SecretManager

    monkeypatch.delenv("DEEPSEEK_API_KEY", raising=False)

    env_file = tmp_path / ".env"
    env_file.write_text(
        "DEEPSEEK_API_KEY=first-reload-secret\n",
        encoding="utf-8",
    )

    manager = SecretManager(
        env_file=env_file,
        override=True,
    )

    received = []
    unsubscribe = manager.subscribe(received.append)

    try:
        assert "first-reload-secret" in received[-1]

        env_file.write_text(
            "DEEPSEEK_API_KEY=second-reload-secret\n",
            encoding="utf-8",
        )

        manager.reload()

        assert "second-reload-secret" in received[-1]
        assert "first-reload-secret" not in received[-1]
    finally:
        unsubscribe()
        monkeypatch.delenv("DEEPSEEK_API_KEY", raising=False)


def test_unsubscribe_stops_notifications():
    from aether.config.secrets import SecretManager

    manager = SecretManager(env_file=None)
    received = []

    unsubscribe = manager.subscribe(received.append)

    assert unsubscribe() is True
    assert unsubscribe() is False

    initial_count = len(received)

    manager.set_secret(
        "AETHER_TEST_SECRET",
        "after-unsubscribe-secret",
    )

    try:
        assert len(received) == initial_count
    finally:
        manager.remove_secret("AETHER_TEST_SECRET")


def test_subscriber_exception_does_not_break_set_secret():
    from aether.config.secrets import SecretManager

    manager = SecretManager(env_file=None)
    received = []

    def broken_callback(snapshot):
        raise RuntimeError("Subscriber failure")

    unsubscribe_broken = manager.subscribe(broken_callback)
    unsubscribe_normal = manager.subscribe(received.append)

    try:
        manager.set_secret(
            "AETHER_TEST_SECRET",
            "safe-secret",
        )

        assert "safe-secret" in manager.get_secrets()
        assert "safe-secret" in received[-1]
    finally:
        unsubscribe_broken()
        unsubscribe_normal()
        manager.remove_secret("AETHER_TEST_SECRET")


def test_subscribe_rejects_non_callable():
    from aether.config.secrets import SecretManager

    manager = SecretManager(env_file=None)

    with pytest.raises(TypeError):
        manager.subscribe("not-a-callback")


def test_subscriber_receives_immutable_snapshot():
    from aether.config.secrets import SecretManager

    manager = SecretManager(env_file=None)
    received = []

    unsubscribe = manager.subscribe(received.append)

    try:
        assert isinstance(received[-1], tuple)
    finally:
        unsubscribe()



def test_runtime_settings_reject_invalid_planning_limits():
    with pytest.raises(ValueError):
        RuntimeSettings(max_plan_steps=0)
    with pytest.raises(ValueError):
        RuntimeSettings(max_replans=-1)
    with pytest.raises(ValueError):
        RuntimeSettings(max_step_attempts=0)


def test_runtime_settings_reject_non_boolean_planning_flag():
    with pytest.raises(TypeError):
        RuntimeSettings(planning_enabled="yes")
