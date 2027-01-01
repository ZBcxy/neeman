
from threading import RLock
from typing import Iterable

from neeman.config.secrets import SecretManager
from neeman.logging.redactor import SecretRedactor


class SecretRedactionSync:
    """同步 SecretManager 与 SecretRedactor 中的密钥。"""

    def __init__(
        self,
        secret_manager: SecretManager,
        redactor: SecretRedactor,
        static_secrets: Iterable[str] | None = None,
    ):
        if not isinstance(secret_manager, SecretManager):
            raise TypeError(
                "secret_manager must be a SecretManager instance."
            )

        if not isinstance(redactor, SecretRedactor):
            raise TypeError(
                "redactor must be a SecretRedactor instance."
            )

        if static_secrets is None:
            static_secrets = ()

        if isinstance(static_secrets, (str, bytes)):
            raise TypeError(
                "static_secrets must be an iterable of strings."
            )

        try:
            provided_secrets = list(static_secrets)
        except TypeError as exc:
            raise TypeError(
                "static_secrets must be an iterable of strings."
            ) from exc

        for secret in provided_secrets:
            if not isinstance(secret, str):
                raise TypeError(
                    "Every static secret must be a string."
                )

            if not secret.strip():
                raise ValueError(
                    "Static secrets cannot be empty."
                )

        self.secret_manager = secret_manager
        self.redactor = redactor

        self._lock = RLock()
        self._closed = False

        # 保留同步器创建前已经登记的密钥。
        existing_secrets = redactor._get_secrets_snapshot()

        self._static_secrets = (
            set(existing_secrets)
            | {
                secret.strip()
                for secret in provided_secrets
            }
        )

        self._dynamic_secrets: set[str] = set()

        # 订阅时会立即收到一次当前密钥快照。
        self._unsubscribe = secret_manager.subscribe(
            self._on_secrets_changed
        )

    def _on_secrets_changed(
        self,
        secrets: tuple[str, ...],
    ) -> None:
        """接收密钥变化并更新脱敏器。"""

        with self._lock:
            if self._closed:
                return

            self._dynamic_secrets = set(secrets)

            combined = (
                self._static_secrets
                | self._dynamic_secrets
            )

            self.redactor.set_secrets(combined)

    def close(self) -> None:
        """解除订阅并恢复静态密钥。"""

        with self._lock:
            if self._closed:
                return

            self._closed = True

            unsubscribe = self._unsubscribe

            # 清除动态密钥，只保留静态密钥。
            self._dynamic_secrets.clear()

            self.redactor.set_secrets(
                self._static_secrets
            )

        unsubscribe()

    @property
    def closed(self) -> bool:
        with self._lock:
            return self._closed
