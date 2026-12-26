import logging

from aether.config.secrets import SecretManager
from aether.logging.filters import SecretRedactionFilter
from aether.logging.redactor import REDACTED, SecretRedactor
from aether.logging.secret_sync import SecretRedactionSync
from aether.logging.setup import setup_logging, shutdown_logging


def test_redactor_recursively_redacts_sensitive_fields_and_text():
    redactor = SecretRedactor(secrets=["literal-secret"])
    result = redactor.redact({
        "api_key": "do-not-show",
        "nested": [
            "Bearer literal-secret",
            {"password": "also-hidden"},
        ],
    })

    assert result["api_key"] == REDACTED
    assert result["nested"][0] == f"Bearer {REDACTED}"
    assert result["nested"][1]["password"] == REDACTED
    assert redactor.redact(b"raw=literal-secret") == f"raw={REDACTED}"


def test_secret_manager_updates_subscribed_redactor():
    manager = SecretManager(env_file=None)
    redactor = SecretRedactor()
    sync = SecretRedactionSync(manager, redactor)

    manager.set_secret("CUSTOM_SERVICE_TOKEN", "rotated-secret")
    assert redactor.redact_text("value=rotated-secret") == f"value={REDACTED}"

    manager.remove_secret("CUSTOM_SERVICE_TOKEN")
    assert redactor.redact_text("value=rotated-secret") == "value=rotated-secret"

    sync.close()
    assert sync.closed is True


def test_logging_filter_redacts_message_and_extra_fields():
    redactor = SecretRedactor(secrets=["log-secret"])
    log_filter = SecretRedactionFilter(redactor=redactor)
    record = logging.LogRecord(
        name="aether.test",
        level=logging.ERROR,
        pathname=__file__,
        lineno=1,
        msg="failed with log-secret",
        args=(),
        exc_info=None,
    )
    record.api_key = "must-not-leak"
    record.context = {"authorization": "Bearer log-secret"}

    assert log_filter.filter(record) is True
    assert "log-secret" not in record.getMessage()
    assert record.api_key == REDACTED
    assert record.context["authorization"] == f"Bearer {REDACTED}"


def test_logging_filter_fails_closed_when_redaction_raises():
    class BrokenRedactor:
        def redact(self, _data):
            raise RuntimeError("redaction failed")

        def redact_text(self, _text):
            raise RuntimeError("redaction failed")

    log_filter = SecretRedactionFilter(redactor=BrokenRedactor())
    record = logging.LogRecord(
        name="aether.test",
        level=logging.ERROR,
        pathname=__file__,
        lineno=1,
        msg="sensitive log-secret",
        args=(),
        exc_info=None,
    )
    record.api_key = "log-secret"

    assert log_filter.filter(record) is True
    assert record.msg == "[LOG REDACTION FAILED]"
    assert record.api_key == "[LOG REDACTION FAILED]"


def test_logging_setup_protects_file_handler_and_secret_rotation(tmp_path):
    manager = SecretManager(env_file=None)
    manager.set_secret("CUSTOM_LOG_TOKEN", "log-file-secret")
    redactor = SecretRedactor(secrets=manager.get_secrets())
    logger_name = "aether.test.phase1.file"

    logger = setup_logging(
        logger_name=logger_name,
        log_dir=tmp_path,
        filename="secure.log",
        console=False,
        file=True,
        secret_manager=manager,
        redactor=redactor,
    )
    try:
        logger.error("request failed: Bearer log-file-secret")
        for handler in logger.handlers:
            handler.flush()
    finally:
        shutdown_logging(logger_name)

    content = (tmp_path / "secure.log").read_text(encoding="utf-8")
    assert "log-file-secret" not in content
    assert REDACTED in content
    manager.remove_secret("CUSTOM_LOG_TOKEN")
