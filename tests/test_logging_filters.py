
import logging

import pytest

from aether.logging import (
    REDACTED,
    SecretRedactionFilter,
    SecretRedactor,
)


@pytest.fixture
def redaction_filter():
    return SecretRedactionFilter()


def make_record(msg, args=(), **kwargs):
    return logging.LogRecord(
        name="aether.test",
        level=logging.INFO,
        pathname="test.py",
        lineno=10,
        msg=msg,
        args=args,
        exc_info=kwargs.get("exc_info"),
    )


def test_filter_redacts_message(redaction_filter):
    record = make_record("api_key=secret123")

    assert redaction_filter.filter(record)
    assert "secret123" not in record.msg
    assert REDACTED in record.msg


def test_filter_preserves_normal_message(redaction_filter):
    message = "Aether Agent started."

    record = make_record(message)
    redaction_filter.filter(record)

    assert record.msg == message


def test_filter_redacts_string_arguments(redaction_filter):
    record = make_record(
        "API key: %s",
        ("api_key=secret123",),
    )

    redaction_filter.filter(record)

    assert "secret123" not in str(record.args)



def test_filter_redacts_dictionary_arguments(redaction_filter):
    record = make_record(
        "Configuration: %(api_key)s",
        ({"api_key": "secret123"},),
    )

    redaction_filter.filter(record)

    assert "secret123" not in record.msg
    assert REDACTED in record.msg
    assert record.args == ()



def test_filter_redacts_tuple_arguments(redaction_filter):
    record = make_record(
        "Values: %s",
        (("token=secret123",),),
    )

    redaction_filter.filter(record)

    assert "secret123" not in str(record.args)


def test_filter_preserves_normal_arguments(redaction_filter):
    record = make_record(
        "User: %s",
        ("admin",),
    )

    redaction_filter.filter(record)

    assert record.msg == "User: admin"
    assert record.args == ()


def test_filter_redacts_exception_info(redaction_filter):
    try:
        raise ValueError("api_key=secret123")
    except ValueError:
        import sys
        exc_info = sys.exc_info()

    record = make_record(
        "Operation failed",
        exc_info=exc_info,
    )

    redaction_filter.filter(record)

    assert record.exc_info is None
    assert record.exc_text is not None
    assert "secret123" not in record.exc_text


def test_filter_redacts_existing_exception_text(redaction_filter):
    record = make_record("Operation failed")
    record.exc_text = "password=secret123"

    redaction_filter.filter(record)

    assert "secret123" not in record.exc_text
    assert REDACTED in record.exc_text


def test_filter_redacts_stack_info(redaction_filter):
    record = make_record("Operation failed")
    record.stack_info = "access_token=secret123"

    redaction_filter.filter(record)

    assert "secret123" not in record.stack_info


def test_filter_handles_redaction_failure():
    class BrokenRedactor:
        def redact(self, data):
            raise RuntimeError("redaction failed")

        def redact_text(self, text):
            raise RuntimeError("redaction failed")

    log_filter = SecretRedactionFilter(
        redactor=BrokenRedactor()
    )

    record = make_record("secret123")

    assert log_filter.filter(record)
    assert record.msg == "[LOG REDACTION FAILED]"
    assert record.args == ()
    assert record.exc_info is None
    assert record.exc_text is None
    assert record.stack_info is None


def test_filter_returns_true(redaction_filter):
    record = make_record("normal message")

    assert redaction_filter.filter(record)


def test_filter_supports_custom_redactor():
    redactor = SecretRedactor(replacement="***")
    log_filter = SecretRedactionFilter(redactor=redactor)

    record = make_record("api_key=secret123")
    log_filter.filter(record)

    assert "***" in record.msg
    assert REDACTED not in record.msg



def test_filter_redacts_formatted_message(redaction_filter):
    record = make_record(
        "Authorization: %s",
        ("Bearer secret123",),
    )

    redaction_filter.filter(record)

    formatted = record.getMessage()

    assert "secret123" not in formatted
    assert REDACTED in formatted
    assert record.args == ()



def test_filter_does_not_modify_unrelated_record_fields(
    redaction_filter,
):
    record = make_record("normal message")

    original_name = record.name
    original_level = record.levelno
    original_lineno = record.lineno

    redaction_filter.filter(record)

    assert record.name == original_name
    assert record.levelno == original_level
    assert record.lineno == original_lineno


def test_filter_redacts_multiple_secrets(redaction_filter):
    record = make_record(
        "api_key=key123 token=token456"
    )

    redaction_filter.filter(record)

    assert "key123" not in record.msg
    assert "token456" not in record.msg
