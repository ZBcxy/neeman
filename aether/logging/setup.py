
import logging
from logging.handlers import RotatingFileHandler
from pathlib import Path

from aether.config.paths import PathManager
from aether.config.secrets import SecretManager
from aether.logging.filters import SecretRedactionFilter
from aether.logging.redactor import SecretRedactor
from aether.logging.secret_sync import SecretRedactionSync


DEFAULT_LOG_FORMAT = (
    "%(asctime)s | %(levelname)-8s | "
    "%(name)s | %(message)s"
)

DEFAULT_DATE_FORMAT = "%Y-%m-%d %H:%M:%S"

MANAGED_HANDLER_ATTRIBUTE = "_aether_managed_handler"
MANAGED_SYNC_ATTRIBUTE = "_aether_secret_sync"
REDACTION_FILTER_ATTRIBUTE = "_aether_redaction_filter"


def _resolve_log_level(level: int | str) -> int:
    """将日志等级转换为 logging 使用的整数等级。"""

    if isinstance(level, bool):
        raise TypeError("Log level cannot be a boolean.")

    if isinstance(level, int):
        if level < 0:
            raise ValueError("Log level cannot be negative.")
        return level

    if isinstance(level, str):
        normalized = level.strip().upper()

        if not normalized:
            raise ValueError("Log level cannot be empty.")

        resolved = logging.getLevelName(normalized)

        if isinstance(resolved, int):
            return resolved

    raise ValueError(f"Invalid log level: {level}")


def _install_redaction_filter(
    handler: logging.Handler,
    log_filter: SecretRedactionFilter,
) -> None:
    """确保 Handler 的第一个过滤器是 Aether 脱敏过滤器。"""

    # 移除之前由 Aether 安装的过滤器，避免重复累积。
    for existing_filter in list(handler.filters):
        if getattr(
            existing_filter,
            REDACTION_FILTER_ATTRIBUTE,
            False,
        ):
            handler.removeFilter(existing_filter)

    setattr(
        log_filter,
        REDACTION_FILTER_ATTRIBUTE,
        True,
    )

    # logging.Handler.filter 按列表顺序执行过滤器。
    handler.filters.insert(0, log_filter)


def _remove_managed_handlers(
    logger: logging.Logger,
) -> None:
    """移除并关闭 Aether 自己创建的 Handler。"""

    for handler in list(logger.handlers):
        if getattr(
            handler,
            MANAGED_HANDLER_ATTRIBUTE,
            False,
        ):
            logger.removeHandler(handler)
            handler.close()


def setup_logging(
    level: int | str = logging.INFO,
    log_dir: str | Path | None = None,
    filename: str = "aether.log",
    console: bool = True,
    file: bool = True,
    max_bytes: int = 10 * 1024 * 1024,
    backup_count: int = 5,
    logger_name: str = "aether",
    log_format: str = DEFAULT_LOG_FORMAT,
    date_format: str = DEFAULT_DATE_FORMAT,
    propagate: bool = False,
    redactor: SecretRedactor | None = None,
    secret_manager: SecretManager | None = None,
    allow_unfiltered_propagation: bool = False,
) -> logging.Logger:
    """初始化 Aether 统一日志系统。

    初始化时会保护当前 Logger 已经挂载的 Handler，
    并为 Aether 新建的 Handler 安装相同的脱敏过滤器。

    注意：
        初始化后新添加的第三方 Handler 不会自动获得
        脱敏过滤器。调用方必须在其接收日志前完成保护。

        propagate=True 会把记录交给父 Logger 的 Handler。
        这些 Handler 不受本函数控制，因此必须由调用方
        确认其具备等效的脱敏保护。
    """

    # -------------------------
    # 1. 参数校验
    # -------------------------

    resolved_level = _resolve_log_level(level)

    if not isinstance(console, bool):
        raise TypeError("console must be a boolean.")

    if not isinstance(file, bool):
        raise TypeError("file must be a boolean.")

    if not isinstance(propagate, bool):
        raise TypeError("propagate must be a boolean.")

    if not isinstance(allow_unfiltered_propagation, bool):
        raise TypeError(
            "allow_unfiltered_propagation must be a boolean."
        )

    if propagate and not allow_unfiltered_propagation:
        raise ValueError(
            "Unfiltered log propagation is disabled by default. "
            "Set allow_unfiltered_propagation=True only when every "
            "upstream output handler applies secret redaction."
        )

    if not isinstance(logger_name, str) or not logger_name.strip():
        raise ValueError("Logger name cannot be empty.")

    if not isinstance(filename, str) or not filename.strip():
        raise ValueError("Log filename cannot be empty.")

    if Path(filename).name != filename:
        raise ValueError(
            "Filename must not contain directory components."
        )

    if not isinstance(max_bytes, int) or isinstance(max_bytes, bool):
        raise TypeError("max_bytes must be an integer.")

    if max_bytes < 0:
        raise ValueError("max_bytes cannot be negative.")

    if not isinstance(backup_count, int) or isinstance(
        backup_count,
        bool,
    ):
        raise TypeError("backup_count must be an integer.")

    if backup_count < 0:
        raise ValueError("backup_count cannot be negative.")

    if not isinstance(log_format, str) or not log_format:
        raise ValueError("Log format cannot be empty.")

    if not isinstance(date_format, str) or not date_format:
        raise ValueError("Date format cannot be empty.")

    if redactor is not None and not isinstance(
        redactor,
        SecretRedactor,
    ):
        raise TypeError("redactor must be a SecretRedactor instance.")

    if secret_manager is not None and not isinstance(
        secret_manager,
        SecretManager,
    ):
        raise TypeError(
            "secret_manager must be a SecretManager instance."
        )

    # -------------------------
    # 2. 获取 Logger 和脱敏器
    # -------------------------

    logger = logging.getLogger(logger_name)

    active_redactor = redactor or SecretRedactor()

    log_filter = SecretRedactionFilter(
        redactor=active_redactor
    )

    # -------------------------
    # 3. 解除旧的密钥同步
    # -------------------------

    old_sync = getattr(
        logger,
        MANAGED_SYNC_ATTRIBUTE,
        None,
    )

    if old_sync is not None:
        old_sync.close()
        delattr(logger, MANAGED_SYNC_ATTRIBUTE)

    # -------------------------
    # 4. 移除旧的 Aether Handler
    # -------------------------

    _remove_managed_handlers(logger)

    # -------------------------
    # 5. 配置 Logger
    # -------------------------

    logger.setLevel(resolved_level)
    logger.propagate = propagate

    formatter = logging.Formatter(
        fmt=log_format,
        datefmt=date_format,
    )

    # -------------------------
    # 6. 保护已经存在的第三方 Handler
    # -------------------------

    for handler in list(logger.handlers):
        _install_redaction_filter(
            handler,
            log_filter,
        )

    # -------------------------
    # 7. 控制台 Handler
    # -------------------------

    if console:
        console_handler = logging.StreamHandler()

        console_handler.setLevel(resolved_level)
        console_handler.setFormatter(formatter)

        _install_redaction_filter(
            console_handler,
            log_filter,
        )

        setattr(
            console_handler,
            MANAGED_HANDLER_ATTRIBUTE,
            True,
        )

        logger.addHandler(console_handler)

    # -------------------------
    # 8. 文件 Handler
    # -------------------------

    if file:
        if log_dir is None:
            log_directory = PathManager().resolve("logs")
        else:
            log_directory = Path(log_dir).expanduser().resolve()

        log_directory.mkdir(
            parents=True,
            exist_ok=True,
        )

        log_file = log_directory / filename

        file_handler = RotatingFileHandler(
            filename=log_file,
            maxBytes=max_bytes,
            backupCount=backup_count,
            encoding="utf-8",
            delay=True,
        )

        file_handler.setLevel(resolved_level)
        file_handler.setFormatter(formatter)

        _install_redaction_filter(
            file_handler,
            log_filter,
        )

        setattr(
            file_handler,
            MANAGED_HANDLER_ATTRIBUTE,
            True,
        )

        logger.addHandler(file_handler)

    # -------------------------
    # 9. 密钥同步
    # -------------------------

    if secret_manager is not None:
        try:
            sync = SecretRedactionSync(
                secret_manager=secret_manager,
                redactor=active_redactor,
            )
        except Exception:
            # 同步初始化失败时，不保留一个看似正常、
            # 实际上没有动态密钥保护的日志配置。
            _remove_managed_handlers(logger)
            raise

        setattr(
            logger,
            MANAGED_SYNC_ATTRIBUTE,
            sync,
        )

    return logger


def shutdown_logging(
    logger_name: str = "aether",
) -> None:
    """关闭 Aether Handler 并解除密钥同步订阅。"""

    if not isinstance(logger_name, str) or not logger_name.strip():
        raise ValueError("Logger name cannot be empty.")

    logger = logging.getLogger(logger_name)

    # 先解除密钥同步订阅。
    sync = getattr(
        logger,
        MANAGED_SYNC_ATTRIBUTE,
        None,
    )

    if sync is not None:
        sync.close()
        delattr(logger, MANAGED_SYNC_ATTRIBUTE)

    # 再关闭 Aether 自己创建的 Handler。
    for handler in list(logger.handlers):
        if getattr(
            handler,
            MANAGED_HANDLER_ATTRIBUTE,
            False,
        ):
            logger.removeHandler(handler)

            try:
                handler.flush()
            except (ValueError, OSError):
                pass
            finally:
                handler.close()
