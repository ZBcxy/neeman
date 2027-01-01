
import logging
from collections.abc import Mapping
from typing import Any

from neeman.logging.redactor import SecretRedactor


REDACTION_FAILED = "[LOG REDACTION FAILED]"
UNSUPPORTED_FIELD = "[UNSUPPORTED LOG FIELD]"


class SecretRedactionFilter(logging.Filter):
    """在日志记录交给输出 Handler 前清理敏感信息。"""

    _STANDARD_RECORD_FIELDS = frozenset(
        logging.LogRecord(
            name="",
            level=logging.INFO,
            pathname="",
            lineno=0,
            msg="",
            args=(),
            exc_info=None,
        ).__dict__.keys()
    )

    def __init__(
        self,
        name: str = "",
        redactor: Any | None = None,
    ):
        super().__init__(name)

        if redactor is not None:
            if not callable(getattr(redactor, "redact", None)):
                raise TypeError(
                    "redactor must provide a callable redact() method."
                )

            if not callable(getattr(redactor, "redact_text", None)):
                raise TypeError(
                    "redactor must provide a callable redact_text() method."
                )

        self.redactor = (
            redactor if redactor is not None else SecretRedactor()
        )

    def _sanitize_extra_value(self, value):
        """递归处理 LogRecord.extra 中的值。"""

        if isinstance(value, str):
            return self.redactor.redact_text(value)

        if value is None or isinstance(value, (bool, int, float)):
            return value

        if isinstance(value, bytes):
            decoded = value.decode("utf-8", errors="replace")
            return self.redactor.redact_text(decoded)

        if isinstance(value, Mapping):
            result = {}

            for key, item in value.items():
                safe_key = key if isinstance(key, str) else str(key)

                result[safe_key] = self._sanitize_extra_value(item)

            return self.redactor.redact(result)

        if isinstance(value, list):
            return [
                self._sanitize_extra_value(item)
                for item in value
            ]

        if isinstance(value, tuple):
            return tuple(
                self._sanitize_extra_value(item)
                for item in value
            )

        if isinstance(value, (set, frozenset)):
            return [
                self._sanitize_extra_value(item)
                for item in value
            ]

        # 未知对象不原样交给 Formatter。
        return self.redactor.redact_text(str(value))

    def _sanitize_extra_fields(
        self,
        record: logging.LogRecord,
    ) -> None:
        """脱敏 LogRecord 中所有非标准字段。"""

        extra_names = [
            key
            for key in record.__dict__
            if key not in self._STANDARD_RECORD_FIELDS
        ]

        for key in extra_names:
            safe_value = self._sanitize_extra_value(
                record.__dict__[key]
            )

            # 字段名也交给 Redactor 检查。
            safe_mapping = self.redactor.redact({
                key: safe_value,
            })

            record.__dict__[key] = safe_mapping[key]

    def _fail_closed(
        self,
        record: logging.LogRecord,
    ) -> None:
        """脱敏发生异常时，不允许原始日志数据继续输出。"""

        record.msg = REDACTION_FAILED
        record.args = ()
        record.exc_info = None
        record.exc_text = None
        record.stack_info = None

        if "message" in record.__dict__:
            record.message = REDACTION_FAILED

        for key in list(record.__dict__):
            if key not in self._STANDARD_RECORD_FIELDS:
                record.__dict__[key] = REDACTION_FAILED

    def filter(self, record: logging.LogRecord) -> bool:
        """脱敏消息、参数、异常、堆栈和扩展字段。"""

        if not isinstance(record, logging.LogRecord):
            return False

        try:
            # 1. 脱敏消息参数。
            record.args = self.redactor.redact(record.args)

            # 2. 格式化消息并脱敏最终文本。
            message = record.getMessage()

            record.msg = self.redactor.redact_text(message)
            record.args = ()

            # 3. 脱敏异常信息。
            if record.exc_info:
                formatter = logging.Formatter()

                exception_text = formatter.formatException(
                    record.exc_info
                )

                record.exc_text = self.redactor.redact_text(
                    exception_text
                )

                # 防止 Formatter 再次处理原始 traceback。
                record.exc_info = None

            elif record.exc_text:
                record.exc_text = self.redactor.redact_text(
                    record.exc_text
                )

            # 4. 脱敏堆栈信息。
            if record.stack_info:
                record.stack_info = self.redactor.redact_text(
                    record.stack_info
                )

            # 5. 脱敏全部 extra 字段。
            self._sanitize_extra_fields(record)

        except Exception:
            self._fail_closed(record)

        return True
