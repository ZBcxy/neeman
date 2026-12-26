import json

import pytest

from aether.config.loader import SettingsLoader
from aether.config.paths import PathManager
from aether.config.settings import ModelSettings, Settings


def test_settings_loader_round_trips_typed_settings(tmp_path):
    paths = PathManager(project_root=tmp_path)
    loader = SettingsLoader(
        config_path=tmp_path / "settings.json",
        path_manager=paths,
    )
    settings = Settings(
        model=ModelSettings(
            provider="deepseek",
            model="deepseek-flash",
            temperature=0.4,
            max_tokens=2048,
            timeout=45,
        )
    )

    loader.save(settings)
    loaded = loader.load()

    assert loaded.model.provider == "deepseek"
    assert loaded.model.model == "deepseek-flash"
    assert loaded.model.temperature == 0.4
    assert loaded.model.max_tokens == 2048
    assert loaded.model.timeout == 45


def test_settings_loader_rejects_secrets_in_json(tmp_path):
    path = tmp_path / "settings.json"
    path.write_text(
        json.dumps({"model": {"api_key": "must-not-be-stored"}}),
        encoding="utf-8",
    )
    loader = SettingsLoader(
        config_path=path,
        path_manager=PathManager(project_root=tmp_path),
    )

    with pytest.raises(ValueError, match="Sensitive configuration"):
        loader.load()


def test_settings_loader_rejects_unknown_sections_and_fields():
    with pytest.raises(ValueError, match="Unknown settings sections"):
        Settings.from_dict({"unexpected": {}})

    with pytest.raises(ValueError, match="Unknown fields"):
        Settings.from_dict({"runtime": {"unknown_option": True}})


def test_path_manager_resolves_relative_paths_from_project_root(tmp_path):
    manager = PathManager(project_root=tmp_path)

    assert manager.resolve("data/aether.db") == (
        tmp_path / "data" / "aether.db"
    )
    assert manager.database_path("state/custom.db") == (
        tmp_path / "state" / "custom.db"
    )
