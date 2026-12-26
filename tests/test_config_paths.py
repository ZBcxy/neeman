
from pathlib import Path

import pytest

from aether.config.paths import PathManager


def test_default_project_root():
    paths = PathManager()

    expected_root = Path(__file__).resolve().parents[1]

    assert paths.project_root == expected_root


def test_custom_project_root(tmp_path):
    paths = PathManager(tmp_path)

    assert paths.project_root == tmp_path.resolve()


def test_resolve_relative_path(tmp_path):
    paths = PathManager(tmp_path)

    result = paths.resolve("data/test.db")

    assert result == (tmp_path / "data" / "test.db").resolve()
    assert result.is_absolute()


def test_resolve_absolute_path(tmp_path):
    paths = PathManager(tmp_path)

    absolute_path = tmp_path / "external" / "test.db"

    result = paths.resolve(absolute_path)

    assert result == absolute_path.resolve()


def test_resolve_rejects_invalid_path(tmp_path):
    paths = PathManager(tmp_path)

    with pytest.raises(TypeError):
        paths.resolve(None)


def test_relative_path_independent_of_working_directory(
    tmp_path,
    monkeypatch,
):
    project_root = tmp_path / "project"
    another_directory = tmp_path / "another"

    project_root.mkdir()
    another_directory.mkdir()

    paths = PathManager(project_root)

    expected = (project_root / "data" / "test.db").resolve()

    monkeypatch.chdir(another_directory)

    assert paths.resolve("data/test.db") == expected


def test_config_paths(tmp_path):
    paths = PathManager(tmp_path)

    assert paths.config_dir == tmp_path / "config"
    assert paths.config_file == tmp_path / "config" / "settings.json"


def test_env_file_path(tmp_path):
    paths = PathManager(tmp_path)

    assert paths.env_file == tmp_path / ".env"


def test_data_dir_path(tmp_path):
    paths = PathManager(tmp_path)

    assert paths.data_dir == tmp_path / "data"


def test_database_file_path(tmp_path):
    paths = PathManager(tmp_path)

    assert paths.database_file == (
        tmp_path / "data" / "aether.db"
    ).resolve()


def test_database_path_with_custom_relative_path(tmp_path):
    paths = PathManager(tmp_path)

    result = paths.database_path("storage/custom.db")

    assert result == (
        tmp_path / "storage" / "custom.db"
    ).resolve()


def test_ensure_directory_creates_directory(tmp_path):
    paths = PathManager(tmp_path)

    result = paths.ensure_directory("data/logs")

    assert result.exists()
    assert result.is_dir()
    assert result == (tmp_path / "data" / "logs").resolve()


def test_ensure_directory_is_idempotent(tmp_path):
    paths = PathManager(tmp_path)

    first = paths.ensure_directory("data/logs")
    second = paths.ensure_directory("data/logs")

    assert first == second
    assert first.is_dir()


def test_ensure_data_dir(tmp_path):
    paths = PathManager(tmp_path)

    result = paths.ensure_data_dir()

    assert result == (tmp_path / "data").resolve()
    assert result.is_dir()


def test_ensure_config_dir(tmp_path):
    paths = PathManager(tmp_path)

    result = paths.ensure_config_dir()

    assert result == (tmp_path / "config").resolve()
    assert result.is_dir()
