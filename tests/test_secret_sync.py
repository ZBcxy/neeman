
from aether.config.secrets import SecretManager
from aether.logging.redactor import SecretRedactor
from aether.logging.secret_sync import SecretRedactionSync


def test_initial_secrets_are_synced(monkeypatch):
    monkeypatch.setenv("OPENAI_API_KEY", "initial-api-secret")

    manager = SecretManager(env_file=None)
    redactor = SecretRedactor()

    sync = SecretRedactionSync(manager, redactor)

    try:
        assert (
            redactor.redact_text("key=initial-api-secret")
            == "key=[REDACTED]"
        )
    finally:
        sync.close()


def test_new_secret_is_synced():
    manager = SecretManager(env_file=None)
    redactor = SecretRedactor()
    sync = SecretRedactionSync(manager, redactor)

    try:
        manager.set_secret(
            "AETHER_SYNC_TEST_SECRET",
            "new-api-secret",
        )

        assert (
            redactor.redact_text("key=new-api-secret")
            == "key=[REDACTED]"
        )
    finally:
        sync.close()
        manager.remove_secret("AETHER_SYNC_TEST_SECRET")


def test_updated_secret_replaces_old_secret():
    manager = SecretManager(env_file=None)
    redactor = SecretRedactor()
    sync = SecretRedactionSync(manager, redactor)

    try:
        manager.set_secret(
            "AETHER_SYNC_TEST_SECRET",
            "old-api-secret",
        )

        manager.set_secret(
            "AETHER_SYNC_TEST_SECRET",
            "new-api-secret",
        )

        assert (
            redactor.redact_text("old-api-secret")
            == "old-api-secret"
        )

        assert (
            redactor.redact_text("new-api-secret")
            == "[REDACTED]"
        )
    finally:
        sync.close()
        manager.remove_secret("AETHER_SYNC_TEST_SECRET")


def test_removed_secret_is_no_longer_synced():
    manager = SecretManager(env_file=None)
    redactor = SecretRedactor()
    sync = SecretRedactionSync(manager, redactor)

    try:
        manager.set_secret(
            "AETHER_SYNC_TEST_SECRET",
            "removed-api-secret",
        )

        manager.remove_secret("AETHER_SYNC_TEST_SECRET")

        assert (
            redactor.redact_text("removed-api-secret")
            == "removed-api-secret"
        )
    finally:
        sync.close()
        manager.remove_secret("AETHER_SYNC_TEST_SECRET")


def test_static_secrets_are_preserved():
    manager = SecretManager(env_file=None)
    redactor = SecretRedactor()

    sync = SecretRedactionSync(
        manager,
        redactor,
        static_secrets=("static-api-secret",),
    )

    try:
        manager.set_secret(
            "AETHER_SYNC_TEST_SECRET",
            "dynamic-api-secret",
        )

        assert (
            redactor.redact_text("static-api-secret")
            == "[REDACTED]"
        )

        assert (
            redactor.redact_text("dynamic-api-secret")
            == "[REDACTED]"
        )
    finally:
        sync.close()
        manager.remove_secret("AETHER_SYNC_TEST_SECRET")


def test_close_stops_future_sync():
    manager = SecretManager(env_file=None)
    redactor = SecretRedactor()
    sync = SecretRedactionSync(manager, redactor)

    sync.close()

    try:
        manager.set_secret(
            "AETHER_SYNC_TEST_SECRET",
            "after-close-secret",
        )

        assert (
            redactor.redact_text("after-close-secret")
            == "after-close-secret"
        )
    finally:
        manager.remove_secret("AETHER_SYNC_TEST_SECRET")


def test_close_can_be_called_multiple_times():
    manager = SecretManager(env_file=None)
    redactor = SecretRedactor()
    sync = SecretRedactionSync(manager, redactor)

    sync.close()
    sync.close()

    assert sync.closed is True
