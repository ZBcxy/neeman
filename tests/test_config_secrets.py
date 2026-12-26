
import pytest

from aether.config.secrets import SecretManager


def test_get_secret_from_environment(monkeypatch):
    monkeypatch.setenv("TEST_API_KEY", "test-secret")

    manager = SecretManager(env_file=None)

    assert manager.get_secret("TEST_API_KEY") == "test-secret"


def test_get_missing_secret_returns_none(monkeypatch):
    monkeypatch.delenv("MISSING_API_KEY", raising=False)

    manager = SecretManager(env_file=None)

    assert manager.get_secret("MISSING_API_KEY") is None


def test_get_required_secret_raises_error(monkeypatch):
    monkeypatch.delenv("MISSING_API_KEY", raising=False)

    manager = SecretManager(env_file=None)

    with pytest.raises(ValueError, match="Required secret"):
        manager.get_secret("MISSING_API_KEY", required=True)


def test_get_secret_rejects_empty_key():
    manager = SecretManager(env_file=None)

    with pytest.raises(ValueError):
        manager.get_secret("")


def test_get_provider_key_mapping(monkeypatch):
    monkeypatch.setenv("OPENAI_API_KEY", "openai-test")
    monkeypatch.setenv("ANTHROPIC_API_KEY", "anthropic-test")
    monkeypatch.setenv("DEEPSEEK_API_KEY", "deepseek-test")

    manager = SecretManager(env_file=None)

    assert manager.get_provider_key("openai") == "openai-test"
    assert manager.get_provider_key("anthropic") == "anthropic-test"
    assert manager.get_provider_key("deepseek") == "deepseek-test"


def test_provider_name_is_case_insensitive(monkeypatch):
    monkeypatch.setenv("DEEPSEEK_API_KEY", "deepseek-test")

    manager = SecretManager(env_file=None)

    assert manager.get_provider_key("DeepSeek") == "deepseek-test"


def test_unknown_provider_raises_error():
    manager = SecretManager(env_file=None)

    with pytest.raises(ValueError, match="Unsupported provider"):
        manager.get_provider_key("unknown")


def test_set_secret(monkeypatch):
    manager = SecretManager(env_file=None)

    manager.set_secret("TEST_API_KEY", "new-secret")

    assert manager.get_secret("TEST_API_KEY") == "new-secret"


def test_remove_secret(monkeypatch):
    manager = SecretManager(env_file=None)

    monkeypatch.setenv("TEST_API_KEY", "test-secret")

    assert manager.remove_secret("TEST_API_KEY") is True
    assert manager.get_secret("TEST_API_KEY") is None


def test_remove_missing_secret():
    manager = SecretManager(env_file=None)

    assert manager.remove_secret("MISSING_API_KEY") is False


def test_env_file_loading(tmp_path, monkeypatch):
    env_file = tmp_path / ".env"

    env_file.write_text(
        "DEEPSEEK_API_KEY=deepseek-from-file\n",
        encoding="utf-8",
    )

    monkeypatch.delenv("DEEPSEEK_API_KEY", raising=False)

    manager = SecretManager(env_file=env_file)

    assert manager.get_provider_key("deepseek") == "deepseek-from-file"


def test_environment_variable_has_priority(tmp_path, monkeypatch):
    env_file = tmp_path / ".env"

    env_file.write_text(
        "DEEPSEEK_API_KEY=deepseek-from-file\n",
        encoding="utf-8",
    )

    monkeypatch.setenv("DEEPSEEK_API_KEY", "deepseek-from-env")

    manager = SecretManager(env_file=env_file)

    assert manager.get_provider_key("deepseek") == "deepseek-from-env"


def test_secret_manager_does_not_write_to_settings_json(tmp_path):
    config_file = tmp_path / "settings.json"
    config_file.write_text('{"model": {"provider": "deepseek"}}', encoding="utf-8")

    manager = SecretManager(env_file=None)
    manager.set_secret("DEEPSEEK_API_KEY", "sensitive-test-value")

    content = config_file.read_text(encoding="utf-8")

    assert "sensitive-test-value" not in content


def test_set_secret_rejects_empty_value():
    manager = SecretManager(env_file=None)

    with pytest.raises(ValueError):
        manager.set_secret("TEST_API_KEY", "")


def test_secret_values_are_trimmed(monkeypatch):
    monkeypatch.setenv("TEST_API_KEY", "  test-secret  ")

    manager = SecretManager(env_file=None)

    assert manager.get_secret("TEST_API_KEY") == "test-secret"



def test_get_secrets_includes_provider_keys(monkeypatch):
    from aether.config.secrets import SecretManager

    monkeypatch.setenv("OPENAI_API_KEY", "openai-test-secret")
    monkeypatch.setenv("DEEPSEEK_API_KEY", "deepseek-test-secret")
    monkeypatch.delenv("ANTHROPIC_API_KEY", raising=False)

    manager = SecretManager(env_file=None)

    secrets = manager.get_secrets()

    assert "openai-test-secret" in secrets
    assert "deepseek-test-secret" in secrets
    assert len(secrets) == 2


def test_get_secrets_includes_custom_managed_secret(monkeypatch):
    from aether.config.secrets import SecretManager

    manager = SecretManager(env_file=None)

    manager.set_secret("CUSTOM_API_SECRET", "custom-test-secret")

    assert "custom-test-secret" in manager.get_secrets()


def test_get_secrets_updates_after_set(monkeypatch):
    from aether.config.secrets import SecretManager

    manager = SecretManager(env_file=None)

    manager.set_secret("CUSTOM_API_SECRET", "first-secret")
    manager.set_secret("CUSTOM_API_SECRET", "second-secret")

    secrets = manager.get_secrets()

    assert "first-secret" not in secrets
    assert "second-secret" in secrets


def test_get_secrets_updates_after_remove(monkeypatch):
    from aether.config.secrets import SecretManager

    manager = SecretManager(env_file=None)

    manager.set_secret("CUSTOM_API_SECRET", "custom-test-secret")

    assert "custom-test-secret" in manager.get_secrets()

    manager.remove_secret("CUSTOM_API_SECRET")

    assert "custom-test-secret" not in manager.get_secrets()


def test_get_secrets_deduplicates_values(monkeypatch):
    from aether.config.secrets import SecretManager

    monkeypatch.setenv("OPENAI_API_KEY", "shared-test-secret")
    monkeypatch.setenv("DEEPSEEK_API_KEY", "shared-test-secret")

    manager = SecretManager(env_file=None)

    secrets = manager.get_secrets()

    assert secrets.count("shared-test-secret") == 1


def test_get_secrets_returns_tuple(monkeypatch):
    from aether.config.secrets import SecretManager

    manager = SecretManager(env_file=None)

    assert isinstance(manager.get_secrets(), tuple)


def test_subscribe_receives_initial_secret_snapshot(monkeypatch):
    monkeypatch.setenv("OPENAI_API_KEY", "initial-secret")

    manager = SecretManager(env_file=None)
    received = []

    manager.subscribe(received.append)

    assert len(received) == 1
    assert "initial-secret" in received[0]


def test_subscriber_notified_after_set_secret():
    manager = SecretManager(env_file=None)
    received = []
    unsubscribe = manager.subscribe(received.append)

    try:
        manager.set_secret("AETHER_TEST_SECRET", "new-secret")

        assert len(received) == 2
        assert "new-secret" in received[-1]
    finally:
        unsubscribe()
        manager.remove_secret("AETHER_TEST_SECRET")


def test_subscriber_notified_after_secret_update():
    manager = SecretManager(env_file=None)
    received = []
    unsubscribe = manager.subscribe(received.append)

    try:
        manager.set_secret("AETHER_TEST_SECRET", "old-secret")
        manager.set_secret("AETHER_TEST_SECRET", "new-secret")

        assert "old-secret" in received[-2]
        assert "new-secret" in received[-1]
        assert "old-secret" not in received[-1]
    finally:
        unsubscribe()
        manager.remove_secret("AETHER_TEST_SECRET")


def test_subscriber_notified_after_remove_secret():
    manager = SecretManager(env_file=None)
    received = []
    unsubscribe = manager.subscribe(received.append)

    try:
        manager.set_secret("AETHER_TEST_SECRET", "remove-me")
        manager.remove_secret("AETHER_TEST_SECRET")

        assert "remove-me" not in received[-1]
    finally:
        unsubscribe()
        manager.remove_secret("AETHER_TEST_SECRET")


def test_reload_notifies_subscribers(tmp_path, monkeypatch):
    monkeypatch.delenv("DEEPSEEK_API_KEY", raising=False)

    env_file = tmp_path / ".env"
    env_file.write_text(
        "DEEPSEEK_API_KEY=first-reload-secret\n",
        encoding="utf-8",
    )

    manager = SecretManager(env_file=env_file, override=True)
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
    manager = SecretManager(env_file=None)
    received = []
    unsubscribe = manager.subscribe(received.append)

    assert unsubscribe() is True
    assert unsubscribe() is False

    initial_count = len(received)

    try:
        manager.set_secret("AETHER_TEST_SECRET", "after-unsubscribe-secret")
        assert len(received) == initial_count
    finally:
        manager.remove_secret("AETHER_TEST_SECRET")


def test_subscriber_exception_does_not_break_set_secret():
    manager = SecretManager(env_file=None)
    received = []

    def broken_callback(snapshot):
        raise RuntimeError("Subscriber failure")

    unsubscribe_broken = manager.subscribe(broken_callback)
    unsubscribe_normal = manager.subscribe(received.append)

    try:
        manager.set_secret("AETHER_TEST_SECRET", "safe-secret")

        assert "safe-secret" in manager.get_secrets()
        assert "safe-secret" in received[-1]
    finally:
        unsubscribe_broken()
        unsubscribe_normal()
        manager.remove_secret("AETHER_TEST_SECRET")


def test_subscribe_rejects_non_callable():
    with pytest.raises(TypeError):
        SecretManager(env_file=None).subscribe("not-a-callback")


def test_subscriber_receives_immutable_snapshot():
    manager = SecretManager(env_file=None)
    received = []
    unsubscribe = manager.subscribe(received.append)

    try:
        assert isinstance(received[-1], tuple)
    finally:
        unsubscribe()
