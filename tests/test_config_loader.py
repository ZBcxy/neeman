
import json

import pytest

from aether.config.loader import SettingsLoader
from aether.config.settings import Settings


def test_load_missing_file_returns_defaults(tmp_path):
    loader = SettingsLoader(tmp_path / "settings.json")

    settings = loader.load()

    assert isinstance(settings, Settings)
    assert settings.model.provider == "openai"
    assert settings.runtime.max_tool_rounds == 8


def test_load_custom_settings(tmp_path):
    config_path = tmp_path / "settings.json"

    config_path.write_text(
        json.dumps({
            "model": {
                "provider": "deepseek",
                "model": "deepseek-chat",
            }
        }),
        encoding="utf-8",
    )

    settings = SettingsLoader(config_path).load()

    assert settings.model.provider == "deepseek"
    assert settings.model.model == "deepseek-chat"


def test_load_merges_missing_defaults(tmp_path):
    config_path = tmp_path / "settings.json"

    config_path.write_text(
        json.dumps({
            "model": {
                "provider": "deepseek",
            }
        }),
        encoding="utf-8",
    )

    settings = SettingsLoader(config_path).load()

    assert settings.model.provider == "deepseek"
    assert settings.model.temperature == 0.7
    assert settings.runtime.max_tool_rounds == 8
    assert settings.app.name == "Aether Agent"


def test_save_and_reload_settings(tmp_path):
    config_path = tmp_path / "settings.json"

    loader = SettingsLoader(config_path)

    settings = Settings.from_dict({
        "model": {
            "provider": "deepseek",
            "model": "deepseek-chat",
        }
    })

    loader.save(settings)

    assert config_path.exists()

    loaded = loader.load()

    assert loaded.model.provider == "deepseek"
    assert loaded.model.model == "deepseek-chat"


def test_save_creates_parent_directory(tmp_path):
    config_path = tmp_path / "nested" / "config" / "settings.json"

    loader = SettingsLoader(config_path)

    loader.save(Settings())

    assert config_path.exists()


def test_load_invalid_json_raises_error(tmp_path):
    config_path = tmp_path / "settings.json"
    config_path.write_text("{invalid json", encoding="utf-8")

    loader = SettingsLoader(config_path)

    with pytest.raises(ValueError, match="Invalid JSON"):
        loader.load()


def test_load_non_dictionary_root_raises_error(tmp_path):
    config_path = tmp_path / "settings.json"
    config_path.write_text(
        json.dumps(["invalid"]),
        encoding="utf-8",
    )

    loader = SettingsLoader(config_path)

    with pytest.raises(TypeError, match="JSON object"):
        loader.load()


def test_load_unknown_section_raises_error(tmp_path):
    config_path = tmp_path / "settings.json"

    config_path.write_text(
        json.dumps({
            "unknown": {}
        }),
        encoding="utf-8",
    )

    loader = SettingsLoader(config_path)

    with pytest.raises(ValueError, match="Unknown settings sections"):
        loader.load()


def test_load_unknown_field_raises_error(tmp_path):
    config_path = tmp_path / "settings.json"

    config_path.write_text(
        json.dumps({
            "model": {
                "unknown_field": "value"
            }
        }),
        encoding="utf-8",
    )

    loader = SettingsLoader(config_path)

    with pytest.raises(ValueError, match="Unknown fields"):
        loader.load()


def test_save_rejects_invalid_object(tmp_path):
    loader = SettingsLoader(tmp_path / "settings.json")

    with pytest.raises(TypeError, match="Settings instance"):
        loader.save({})

@pytest.mark.parametrize(
    "data",
    [
        {"model": {"api_key": "test-secret"}},
        {"model": {"secret_key": "test-secret"}},
        {"model": {"access_token": "test-token"}},
        {"model": {"nested": {"password": "test-password"}}},
    ],
)
def test_loader_rejects_sensitive_fields(tmp_path, data):
    config_path = tmp_path / "settings.json"

    config_path.write_text(
        json.dumps(data),
        encoding="utf-8",
    )

    loader = SettingsLoader(config_path)

    with pytest.raises(ValueError, match="Sensitive configuration"):
        loader.load()


def test_loader_rejects_sensitive_fields_before_saving(tmp_path):
    config_path = tmp_path / "settings.json"
    loader = SettingsLoader(config_path)

    settings = Settings()
    settings.model.__dict__["api_key"] = "test-secret"

    with pytest.raises(ValueError, match="Sensitive configuration"):
        loader.save(settings)

    assert not config_path.exists()
