
import json
import os
import tempfile
from copy import deepcopy
from pathlib import Path
from typing import Any

from neeman.config.defaults import DEFAULT_SETTINGS
from neeman.config.paths import PathManager
from neeman.config.settings import Settings, reject_sensitive_fields


class SettingsLoader:
    """Neeman 配置加载与持久化管理器。"""

    def __init__(
        self,
        config_path: str | Path | None = None,
        path_manager: PathManager | None = None,
    ):
        self.path_manager = path_manager or PathManager()

        if config_path is None:
            self.config_path = self.path_manager.config_file
        else:
            self.config_path = self.path_manager.resolve(config_path)

    def load(self) -> Settings:
        """加载配置文件，不存在时使用默认配置。"""

        if not self.config_path.exists():
            return Settings.from_dict(deepcopy(DEFAULT_SETTINGS))

        try:
            with self.config_path.open(
                "r",
                encoding="utf-8",
            ) as file:
                user_settings = json.load(file)

        except json.JSONDecodeError as exc:
            raise ValueError(
                f"Invalid JSON configuration: {exc}"
            ) from exc

        except OSError as exc:
            raise RuntimeError(
                f"Unable to read configuration file: {exc}"
            ) from exc

        if not isinstance(user_settings, dict):
            raise TypeError(
                "Configuration root must be a JSON object."
            )

        reject_sensitive_fields(user_settings)

        merged = self._merge(
            deepcopy(DEFAULT_SETTINGS),
            user_settings,
        )

        return Settings.from_dict(merged)

    def save(self, settings: Settings) -> None:
        """使用原子写入方式保存配置。"""

        if not isinstance(settings, Settings):
            raise TypeError(
                "Expected a Settings instance."
            )

        data = settings.to_dict()

        self.config_path.parent.mkdir(
            parents=True,
            exist_ok=True,
        )

        temporary_path = None

        try:
            with tempfile.NamedTemporaryFile(
                mode="w",
                encoding="utf-8",
                dir=self.config_path.parent,
                prefix=f".{self.config_path.name}.",
                suffix=".tmp",
                delete=False,
            ) as temporary_file:

                temporary_path = Path(temporary_file.name)

                json.dump(
                    data,
                    temporary_file,
                    ensure_ascii=False,
                    indent=4,
                )

                temporary_file.flush()
                os.fsync(temporary_file.fileno())

            os.replace(
                temporary_path,
                self.config_path,
            )

        except OSError as exc:
            raise RuntimeError(
                f"Unable to save configuration file: {exc}"
            ) from exc

        finally:
            if temporary_path is not None:
                try:
                    if temporary_path.exists():
                        temporary_path.unlink()
                except OSError:
                    pass

    @classmethod
    def _merge(
        cls,
        defaults: dict[str, Any],
        overrides: dict[str, Any],
    ) -> dict[str, Any]:
        """递归合并用户配置和默认配置。"""

        result = deepcopy(defaults)

        for key, value in overrides.items():

            if (
                key in result
                and isinstance(result[key], dict)
                and isinstance(value, dict)
            ):
                result[key] = cls._merge(
                    result[key],
                    value,
                )

            else:
                result[key] = deepcopy(value)

        return result
