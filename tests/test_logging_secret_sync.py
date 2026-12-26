from aether.config.secrets import SecretManager
from aether.logging.redactor import SecretRedactor
from aether.logging.secret_sync import SecretRedactionSync
from aether.logging.setup import (
    MANAGED_SYNC_ATTRIBUTE,
    setup_logging,
    shutdown_logging,
)


def test_logging_syncs_initial_secrets():
    manager = SecretManager(env_file=None)
    manager.set_secret(
        "AETHER_LOG_TEST_SECRET",
        "initial-log-secret",
    )

    redactor = SecretRedactor()

    try:
        setup_logging(
            logger_name="aether.test.initial_sync",
            console=False,
            file=False,
            redactor=redactor,
            secret_manager=manager,
        )

        assert (
            redactor.redact_text("key=initial-log-secret")
            == "key=[REDACTED]"
        )
    finally:
        shutdown_logging("aether.test.initial_sync")
        manager.remove_secret("AETHER_LOG_TEST_SECRET")


def test_logging_syncs_secret_updates():
    manager = SecretManager(env_file=None)
    redactor = SecretRedactor()
    logger_name = "aether.test.secret_updates"

    try:
        setup_logging(
            logger_name=logger_name,
            console=False,
            file=False,
            redactor=redactor,
            secret_manager=manager,
        )

        manager.set_secret(
            "AETHER_LOG_TEST_SECRET",
            "old-log-secret",
        )

        assert redactor.redact_text("old-log-secret") == "[REDACTED]"

        manager.set_secret(
            "AETHER_LOG_TEST_SECRET",
            "new-log-secret",
        )

        assert redactor.redact_text("old-log-secret") == "old-log-secret"
        assert redactor.redact_text("new-log-secret") == "[REDACTED]"
    finally:
        shutdown_logging(logger_name)
        manager.remove_secret("AETHER_LOG_TEST_SECRET")


def test_repeated_initialization_replaces_old_subscription():
    manager_one = SecretManager(env_file=None)
    manager_two = SecretManager(env_file=None)

    redactor = SecretRedactor()
    logger_name = "aether.test.repeated_sync"

    try:
        setup_logging(
            logger_name=logger_name,
            console=False,
            file=False,
            redactor=redactor,
            secret_manager=manager_one,
        )

        setup_logging(
            logger_name=logger_name,
            console=False,
            file=False,
            redactor=redactor,
            secret_manager=manager_two,
        )

        manager_one.set_secret(
            "AETHER_OLD_MANAGER_SECRET",
            "old-manager-secret",
        )

        assert (
            redactor.redact_text("old-manager-secret")
            == "old-manager-secret"
        )

        manager_two.set_secret(
            "AETHER_NEW_MANAGER_SECRET",
            "new-manager-secret",
        )

        assert (
            redactor.redact_text("new-manager-secret")
            == "[REDACTED]"
        )

    finally:
        shutdown_logging(logger_name)
        manager_one.remove_secret("AETHER_OLD_MANAGER_SECRET")
        manager_two.remove_secret("AETHER_NEW_MANAGER_SECRET")


def test_shutdown_logging_stops_secret_sync():
    manager = SecretManager(env_file=None)
    redactor = SecretRedactor()
    logger_name = "aether.test.shutdown_sync"

    setup_logging(
        logger_name=logger_name,
        console=False,
        file=False,
        redactor=redactor,
        secret_manager=manager,
    )

    logger = setup_logging(
        logger_name=logger_name,
        console=False,
        file=False,
        redactor=redactor,
        secret_manager=manager,
    )

    assert hasattr(logger, MANAGED_SYNC_ATTRIBUTE)

    shutdown_logging(logger_name)

    assert not hasattr(logger, MANAGED_SYNC_ATTRIBUTE)

    try:
        manager.set_secret(
            "AETHER_SHUTDOWN_TEST_SECRET",
            "after-shutdown-secret",
        )

        assert (
            redactor.redact_text("after-shutdown-secret")
            == "after-shutdown-secret"
        )
    finally:
        manager.remove_secret("AETHER_SHUTDOWN_TEST_SECRET")
        shutdown_logging(logger_name)



def test_existing_redactor_secrets_are_preserved():
    manager = SecretManager(env_file=None)
    redactor = SecretRedactor()

    redactor.add_secret("preexisting-static-secret")

    sync = SecretRedactionSync(manager, redactor)

    try:
        manager.set_secret(
            "AETHER_SYNC_TEST_SECRET",
            "dynamic-secret",
        )

        assert (
            redactor.redact_text("preexisting-static-secret")
            == "[REDACTED]"
        )

        assert (
            redactor.redact_text("dynamic-secret")
            == "[REDACTED]"
        )
    finally:
        sync.close()
        manager.remove_secret("AETHER_SYNC_TEST_SECRET")


def test_close_restores_static_secrets_and_removes_dynamic_secrets():
    manager = SecretManager(env_file=None)
    redactor = SecretRedactor()

    redactor.add_secret("static-secret")

    sync = SecretRedactionSync(manager, redactor)

    try:
        manager.set_secret(
            "AETHER_SYNC_TEST_SECRET",
            "dynamic-secret",
        )

        sync.close()

        assert (
            redactor.redact_text("static-secret")
            == "[REDACTED]"
        )

        assert (
            redactor.redact_text("dynamic-secret")
            == "dynamic-secret"
        )
    finally:
        sync.close()
        manager.remove_secret("AETHER_SYNC_TEST_SECRET")
