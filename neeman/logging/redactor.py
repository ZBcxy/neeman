
import re
from threading import RLock
from typing import Any, Iterable


REDACTED = "[REDACTED]"


SENSITIVE_FIELD_NAMES = {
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
}


class SecretRedactor:
    """Neeman 统一敏感信息脱敏引擎。"""

    def __init__(
        self,
        replacement: str = REDACTED,
        secrets: Iterable[str] | None = None,
    ):
        if not isinstance(replacement, str) or not replacement:
            raise ValueError("Replacement must be a non-empty string.")

        self.replacement = replacement

        self._lock = RLock()
        self._secrets: set[str] = set()

        self._text_patterns = [
            # Authorization: Bearer xxx
            re.compile(
                r"(?i)(\bBearer\s+)[A-Za-z0-9._~+/=-]+"
            ),

            # API Key / Secret / Token 等键值形式
            re.compile(
                r"""(?ix)
                (
                    ["']?
                    (?:api[_-]?key|client[_-]?secret|
                    access[_-]?token|refresh[_-]?token|
                    auth[_-]?token|authorization|
                    password|passwd|secret[_-]?key|
                    private[_-]?key|credential|token)
                    ["']?
                    \s*[:=]\s*
                    ["']?
                )
                ([^\s"',;}\]]+)
                """
            ),

            # URL 查询参数中的敏感信息
            re.compile(
                r"""(?ix)
                (
                    [\?&]
                    (?:api[_-]?key|access[_-]?token|
                    refresh[_-]?token|auth[_-]?token|
                    password|secret|token)
                    =
                )
                ([^&#\s]+)
                """
            ),
        ]

        if secrets is not None:
            self.set_secrets(secrets)

    @staticmethod
    def normalize_field_name(name: str) -> str:
        """统一字段名称格式。"""

        return name.strip().lower().replace("-", "_")

    def is_sensitive_field(self, name: Any) -> bool:
        """判断字段名是否属于敏感字段。"""

        if not isinstance(name, str):
            return False

        normalized = self.normalize_field_name(name)

        return normalized in SENSITIVE_FIELD_NAMES

    def add_secret(self, secret: str) -> None:
        """添加一个需要精确匹配脱敏的密钥。"""

        if not isinstance(secret, str):
            raise TypeError("Secret must be a string.")

        secret = secret.strip()

        if not secret:
            raise ValueError("Secret cannot be empty.")

        if secret == self.replacement:
            return

        with self._lock:
            self._secrets.add(secret)

    def remove_secret(self, secret: str) -> bool:
        """移除一个已登记的密钥。"""

        if not isinstance(secret, str):
            raise TypeError("Secret must be a string.")

        with self._lock:
            if secret in self._secrets:
                self._secrets.remove(secret)
                return True

        return False

    def set_secrets(self, secrets: Iterable[str]) -> None:
        """批量替换当前登记的密钥集合。"""

        if isinstance(secrets, (str, bytes)):
            raise TypeError("Secrets must be an iterable of strings.")

        try:
            values = list(secrets)
        except TypeError as exc:
            raise TypeError(
                "Secrets must be an iterable of strings."
            ) from exc

        normalized = set()

        for secret in values:
            if not isinstance(secret, str):
                raise TypeError("Every secret must be a string.")

            secret = secret.strip()

            if not secret:
                raise ValueError("Secret cannot be empty.")

            if secret != self.replacement:
                normalized.add(secret)

        with self._lock:
            self._secrets = normalized

    def clear_secrets(self) -> None:
        """清空所有登记的精确匹配密钥。"""

        with self._lock:
            self._secrets.clear()

    def _get_secrets_snapshot(self) -> list[str]:
        """获取按长度降序排列的密钥快照。"""

        with self._lock:
            return sorted(
                self._secrets,
                key=len,
                reverse=True,
            )

    def redact_text(self, text: str) -> str:
        """脱敏普通文本中的密钥和凭据。"""

        if not isinstance(text, str):
            raise TypeError("Text must be a string.")

        result = text

        # First sanitize structured credential formats. Running these
        # patterns before exact-secret replacement prevents the replacement
        # marker itself from being matched again (for example, a secret in
        # "credential=<secret>" must not become "[REDACTED]]").
        for pattern in self._text_patterns:
            result = pattern.sub(
                lambda match: (
                    match.group(1) + self.replacement
                ),
                result,
            )

        # Then replace registered literal secrets, longest values first.
        for secret in self._get_secrets_snapshot():
            result = result.replace(
                secret,
                self.replacement,
            )

        return result

    def redact(self, data: Any) -> Any:
        """递归脱敏字典、列表、元组和普通文本。"""

        if isinstance(data, dict):
            result = {}

            for key, value in data.items():
                if self.is_sensitive_field(key):
                    result[key] = self.replacement
                else:
                    result[key] = self.redact(value)

            return result

        if isinstance(data, list):
            return [
                self.redact(item)
                for item in data
            ]

        if isinstance(data, tuple):
            return tuple(
                self.redact(item)
                for item in data
            )

        if isinstance(data, str):
            return self.redact_text(data)

        if isinstance(data, bytes):
            return self.redact_text(
                data.decode("utf-8", errors="replace")
            )

        if data is None or isinstance(data, (bool, int, float)):
            return data

        # Unknown objects may stringify to text containing credentials.
        return self.redact_text(str(data))
