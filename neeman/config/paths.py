
import os
from pathlib import Path


def _default_project_root() -> Path:
    """Resolve the application home for source checkouts and installed wheels.

    ``NEEMAN_HOME`` always takes precedence. In a source checkout the project
    root is used so local ``config/``, ``data/`` and ``.env`` keep working.
    For an installed wheel the package lives under site-packages, so user
    configuration/data defaults to ``~/.neeman`` instead.
    """

    configured = os.getenv("NEEMAN_HOME")
    if configured and configured.strip():
        return Path(configured.strip()).expanduser().resolve()

    package_root = Path(__file__).resolve().parents[2]
    if (package_root / "pyproject.toml").is_file() and (
        package_root / "neeman"
    ).is_dir():
        return package_root

    return (Path.home() / ".neeman").resolve()


class PathManager:
    """Neeman 统一路径管理器。

    所有相对路径均以项目根目录（源码模式）或用户应用目录
    （安装包模式，默认 ~/.neeman）为基准，不依赖程序当前工作目录。
    """

    def __init__(
        self,
        project_root: str | Path | None = None,
    ):
        if project_root is None:
            project_root = _default_project_root()

        self.project_root = Path(project_root).expanduser().resolve()

    def resolve(self, path: str | Path) -> Path:
        """将路径解析为绝对路径。"""

        if not isinstance(path, (str, Path)):
            raise TypeError("Path must be a string or Path object.")

        result = Path(path).expanduser()

        if not result.is_absolute():
            result = self.project_root / result

        return result.resolve()

    @property
    def config_dir(self) -> Path:
        """配置目录。"""
        return self.project_root / "config"

    @property
    def config_file(self) -> Path:
        """主配置文件。"""
        return self.config_dir / "settings.json"

    @property
    def env_file(self) -> Path:
        """环境变量文件。"""
        return self.project_root / ".env"

    @property
    def data_dir(self) -> Path:
        """应用数据目录。"""
        return self.project_root / "data"

    @property
    def database_file(self) -> Path:
        """默认 SQLite 数据库文件。"""
        return self.resolve("data/neeman.db")

    def database_path(self, configured_path: str | Path) -> Path:
        """解析配置文件中指定的数据库路径。"""
        return self.resolve(configured_path)

    def ensure_directory(self, path: str | Path) -> Path:
        """确保指定目录存在，并返回绝对路径。"""
        directory = self.resolve(path)
        directory.mkdir(parents=True, exist_ok=True)
        return directory

    def ensure_data_dir(self) -> Path:
        """确保应用数据目录存在。"""
        return self.ensure_directory(self.data_dir)

    def ensure_config_dir(self) -> Path:
        """确保配置目录存在。"""
        return self.ensure_directory(self.config_dir)
