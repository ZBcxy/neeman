
import pytest

from aether.logging import REDACTED, SecretRedactor


@pytest.fixture
def redactor():
    return SecretRedactor()


def test_redact_sensitive_dictionary_field(redactor):
    result = redactor.redact({
        "api_key": "sk-secret",
        "username": "admin",
    })

    assert result["api_key"] == REDACTED
    assert result["username"] == "admin"


def test_redact_nested_dictionary(redactor):
    data = {
        "config": {
            "api_key": "secret-value",
            "name": "Aether",
        }
    }

    result = redactor.redact(data)

    assert result["config"]["api_key"] == REDACTED
    assert result["config"]["name"] == "Aether"


def test_redact_list(redactor):
    result = redactor.redact([
        {"token": "secret"},
        {"username": "admin"},
    ])

    assert result[0]["token"] == REDACTED
    assert result[1]["username"] == "admin"


def test_redact_tuple(redactor):
    result = redactor.redact((
        {"password": "secret"},
        "normal text",
    ))

    assert result[0]["password"] == REDACTED
    assert result[1] == "normal text"


@pytest.mark.parametrize(
    "field",
    [
        "api_key",
        "apikey",
        "secret",
        "secret_key",
        "client_secret",
        "access_token",
        "refresh_token",
        "auth_token",
        "authorization",
        "password",
        "passwd",
        "credential",
        "credentials",
        "private_key",
        "token",
    ],
)
def test_sensitive_field_names(redactor, field):
    result = redactor.redact({field: "secret-value"})

    assert result[field] == REDACTED


def test_redact_bearer_token(redactor):
    result = redactor.redact_text(
        "Authorization: Bearer abc123"
    )

    assert "abc123" not in result
    assert "REDACTED" in result


def test_redact_api_key_assignment(redactor):
    result = redactor.redact_text(
        "api_key=sk-test-123"
    )

    assert "sk-test-123" not in result
    assert REDACTED in result


def test_redact_json_style_secret(redactor):
    result = redactor.redact_text(
        '{"api_key": "secret-value"}'
    )

    assert "secret-value" not in result
    assert REDACTED in result


def test_redact_url_query_token(redactor):
    result = redactor.redact_text(
        "https://example.com/api?access_token=secret123"
    )

    assert "secret123" not in result
    assert REDACTED in result


def test_preserve_normal_text(redactor):
    text = "Aether Agent is running normally."

    assert redactor.redact_text(text) == text


def test_preserve_normal_dictionary_fields(redactor):
    data = {
        "username": "admin",
        "project": "Aether",
        "version": "0.1.0",
    }

    assert redactor.redact(data) == data


def test_custom_replacement():
    redactor = SecretRedactor(replacement="***")

    result = redactor.redact({
        "api_key": "secret",
    })

    assert result["api_key"] == "***"


def test_empty_replacement_rejected():
    with pytest.raises(ValueError):
        SecretRedactor(replacement="")


def test_invalid_text_type(redactor):
    with pytest.raises(TypeError):
        redactor.redact_text(123)


def test_normalize_field_name(redactor):
    assert redactor.normalize_field_name("API-KEY") == "api_key"


def test_non_string_dictionary_key(redactor):
    data = {
        123: "normal value",
    }

    assert redactor.redact(data) == data
