
import json
from pathlib import Path

from aether.config.loader import SettingsLoader
from aether.config.paths import PathManager
from aether.config.settings import Settings


def test_loader_uses_project_config_path(tmp_path):
    paths = PathManager(tmp_path)
    loader = SettingsLoader(path_manager=paths)

    assert loader.config_path == (
        tmp_path / "config" / "settings.json"
    ).resolve()


def test_loader_relative_config_path_uses_project_root(tmp_path):
    paths = PathManager(tmp_path)

    loader = SettingsLoader(
        config_path="custom/settings.json",
        path_manager=paths,
    )

    assert loader.config_path == (
        tmp_path / "custom" / "settings.json"
    ).resolve()


def test_loader_absolute_config_path_is_preserved(tmp_path):
    config_file = tmp_path / "external" / "settings.json"

    loader = SettingsLoader(config_path=config_file)

    assert loader.config_path == config_file.resolve()


def test_loader_loads_from_project_root_after_chdir(
    tmp_path,
    monkeypatch,
):
    project_root = tmp_path / "project"
    another_directory = tmp_path / "another"

    config_dir = project_root / "config"
    config_dir.mkdir(parents=True)
    another_directory.mkdir()

    config_file = config_dir / "settings.json"

    config_file.write_text(
        json.dumps({
            "model": {
                "provider": "deepseek",
                "model": "deepseek-chat",
            }
        }),
        encoding="utf-8",
    )

    paths = PathManager(project_root)
    loader = SettingsLoader(path_manager=paths)

    monkeypatch.chdir(another_directory)

    settings = loader.load()

    assert settings.model.provider == "deepseek"
    assert settings.model.model == "deepseek-chat"


def test_loader_saves_to_project_root_after_chdir(
    tmp_path,
    monkeypatch,
):
    project_root = tmp_path / "project"
    another_directory = tmp_path / "another"

    project_root.mkdir()
    another_directory.mkdir()

    paths = PathManager(project_root)
    loader = SettingsLoader(path_manager=paths)

    monkeypatch.chdir(another_directory)

    settings = Settings()
    settings.model.provider = "deepseek"
    settings.model.model = "deepseek-chat"

    loader.save(settings)

    saved_file = project_root / "config" / "settings.json"

    assert saved_file.exists()

    saved_data = json.loads(
        saved_file.read_text(encoding="utf-8")
    )

    assert saved_data["model"]["provider"] == "deepseek"
    assert saved_data["model"]["model"] == "deepseek-chat"


def test_loader_loads_default_settings_without_config_file(
    tmp_path,
):
    paths = PathManager(tmp_path)
    loader = SettingsLoader(path_manager=paths)

    settings = loader.load()

    assert settings.model.provider == "openai"
    assert settings.model.model == "gpt-4o"


def test_loader_save_and_reload(tmp_path):
    paths = PathManager(tmp_path)
    loader = SettingsLoader(path_manager=paths)

    settings = Settings()
    settings.model.provider = "deepseek"
    settings.model.model = "deepseek-chat"

    loader.save(settings)

    restored = loader.load()

    assert restored.model.provider == "deepseek"
    assert restored.model.model == "deepseek-chat"
