
import os
import threading
from pathlib import Path
from typing import Callable

from dotenv import load_dotenv


PROVIDER_ENV_KEYS = {
    "openai": "OPENAI_API_KEY",
    "anthropic": "ANTHROPIC_API_KEY",
    "deepseek": "DEEPSEEK_API_KEY",
}

SecretChangeCallback = Callable[[tuple[str, ...]], None]


class SecretManager:
    """Aether API 密钥管理器。

    支持：
    - 环境变量和 .env 文件加载
    - Provider API Key 管理
    - 自定义密钥管理
    - 密钥变更订阅
    """

    def __init__(
        self,
        env_file: str | Path | None = ".env",
        override: bool = False,
    ):
        self.env_file = (
            Path(env_file)
            if env_file is not None
            else None
        )

        self.override = override

        self._managed_secret_keys: set[str] = set()

        self._lock = threading.RLock()
        self._subscribers: dict[int, SecretChangeCallback] = {}
        self._next_subscriber_id = 1

        if self.env_file is not None:
            load_dotenv(
                dotenv_path=self.env_file,
                override=self.override,
            )

    def get_secret(
        self,
        key: str,
        required: bool = False,
    ) -> str | None:
        """读取指定环境变量中的密钥。"""

        if not isinstance(key, str) or not key.strip():
            raise ValueError("Secret key cannot be empty.")

        value = os.getenv(key)

        if value is not None:
            value = value.strip()

        if not value:
            if required:
                raise ValueError(
                    f"Required secret is missing: {key}"
                )

            return None

        return value

    def get_provider_key(
        self,
        provider: str,
        required: bool = False,
    ) -> str | None:
        """根据模型供应商读取对应 API Key。"""

        if not isinstance(provider, str):
            raise TypeError("Provider must be a string.")

        provider = provider.strip().lower()

        env_key = PROVIDER_ENV_KEYS.get(provider)

        if env_key is None:
            raise ValueError(
                f"Unsupported provider: {provider}"
            )

        return self.get_secret(
            env_key,
            required=required,
        )

    def get_secrets(self) -> tuple[str, ...]:
        """获取当前管理的所有非空密钥值。"""

        with self._lock:
            keys = set(PROVIDER_ENV_KEYS.values())
            keys.add("AETHER_API_KEY")
            keys.update(self._managed_secret_keys)

            secrets = set()

            for key in keys:
                value = self.get_secret(key)

                if value:
                    secrets.add(value)

            return tuple(sorted(secrets))

    def subscribe(
        self,
        callback: SecretChangeCallback,
    ) -> Callable[[], bool]:
        """订阅密钥变更。

        订阅成功后立即发送一次当前密钥快照。

        返回取消订阅函数。重复取消不会产生副作用。
        """

        if not callable(callback):
            raise TypeError("Callback must be callable.")

        with self._lock:
            subscriber_id = self._next_subscriber_id
            self._next_subscriber_id += 1

            self._subscribers[subscriber_id] = callback
            snapshot = self.get_secrets()

        # 回调在锁外执行。
        self._notify_one(callback, snapshot)

        def unsubscribe() -> bool:
            with self._lock:
                return (
                    self._subscribers.pop(
                        subscriber_id,
                        None,
                    )
                    is not None
                )

        return unsubscribe

    def _notify_one(
        self,
        callback: SecretChangeCallback,
        snapshot: tuple[str, ...],
    ) -> None:
        """通知单个订阅者，隔离回调异常。"""

        try:
            callback(snapshot)
        except Exception:
            # 订阅者失败不得影响密钥管理流程。
            # 不记录异常内容，避免泄露敏感数据。
            pass

    def _notify_subscribers(self) -> None:
        """向所有订阅者发送最新密钥快照。"""

        with self._lock:
            snapshot = self.get_secrets()
            callbacks = list(self._subscribers.values())

        # 不持有内部锁执行外部回调。
        for callback in callbacks:
            self._notify_one(callback, snapshot)

    def set_secret(
        self,
        key: str,
        value: str,
    ) -> None:
        """设置当前进程的环境变量，不写入文件。"""

        if not isinstance(key, str) or not key.strip():
            raise ValueError("Secret key cannot be empty.")

        if not isinstance(value, str) or not value.strip():
            raise ValueError("Secret value cannot be empty.")

        key = key.strip()
        value = value.strip()

        with self._lock:
            previous_value = os.getenv(key)

            os.environ[key] = value
            self._managed_secret_keys.add(key)

            changed = previous_value != value

        if changed:
            self._notify_subscribers()

    def remove_secret(self, key: str) -> bool:
        """删除当前进程中的指定环境变量。"""

        if not isinstance(key, str) or not key.strip():
            raise ValueError("Secret key cannot be empty.")

        key = key.strip()

        with self._lock:
            existed = key in os.environ

            if existed:
                del os.environ[key]

            was_managed = key in self._managed_secret_keys
            self._managed_secret_keys.discard(key)

            changed = existed or was_managed

        if changed:
            self._notify_subscribers()

        return existed

    def reload(self) -> None:
        """重新加载 .env 文件并通知订阅者。"""

        if self.env_file is None:
            return

        with self._lock:
            load_dotenv(
                dotenv_path=self.env_file,
                override=self.override,
            )

        self._notify_subscribers()
