
import logging

import pytest

from aether.logging import (
    setup_logging,
    shutdown_logging,
)


@pytest.fixture
def logger_name():
    return "aether.test.setup"


@pytest.fixture
def cleanup_logger(logger_name):
    yield
    shutdown_logging(logger_name)


def test_setup_console_only(logger_name, capsys, cleanup_logger):
    logger = setup_logging(
        logger_name=logger_name,
        console=True,
        file=False,
    )

    logger.info("Console test")

    output = capsys.readouterr().err

    assert "Console test" in output


def test_setup_file_only(logger_name, tmp_path, cleanup_logger):
    logger = setup_logging(
        logger_name=logger_name,
        console=False,
        file=True,
        log_dir=tmp_path,
    )

    logger.info("File logging test")
    shutdown_logging(logger_name)

    log_file = tmp_path / "aether.log"

    assert log_file.exists()
    assert "File logging test" in log_file.read_text(
        encoding="utf-8"
    )


def test_setup_console_and_file(
    logger_name,
    tmp_path,
    capsys,
    cleanup_logger,
):
    logger = setup_logging(
        logger_name=logger_name,
        console=True,
        file=True,
        log_dir=tmp_path,
    )

    logger.info("Combined logging test")

    console_output = capsys.readouterr().err

    shutdown_logging(logger_name)

    file_output = (
        tmp_path / "aether.log"
    ).read_text(encoding="utf-8")

    assert "Combined logging test" in console_output
    assert "Combined logging test" in file_output


def test_secret_redaction_in_console(
    logger_name,
    capsys,
    cleanup_logger,
):
    logger = setup_logging(
        logger_name=logger_name,
        console=True,
        file=False,
    )

    logger.warning("api_key=secret123")

    output = capsys.readouterr().err

    assert "secret123" not in output
    assert "[REDACTED]" in output


def test_secret_redaction_in_file(
    logger_name,
    tmp_path,
    cleanup_logger,
):
    logger = setup_logging(
        logger_name=logger_name,
        console=False,
        file=True,
        log_dir=tmp_path,
    )

    logger.warning("api_key=secret123")

    shutdown_logging(logger_name)

    content = (
        tmp_path / "aether.log"
    ).read_text(encoding="utf-8")

    assert "secret123" not in content
    assert "[REDACTED]" in content


def test_dictionary_secret_redaction(
    logger_name,
    tmp_path,
    cleanup_logger,
):
    logger = setup_logging(
        logger_name=logger_name,
        console=False,
        file=True,
        log_dir=tmp_path,
    )

    logger.info(
        "Configuration: %s",
        {"api_key": "secret123"},
    )

    shutdown_logging(logger_name)

    content = (
        tmp_path / "aether.log"
    ).read_text(encoding="utf-8")

    assert "secret123" not in content
    assert "[REDACTED]" in content


def test_setup_log_level(
    logger_name,
    capsys,
    cleanup_logger,
):
    logger = setup_logging(
        logger_name=logger_name,
        level="WARNING",
        console=True,
        file=False,
    )

    logger.debug("Debug message")
    logger.info("Info message")
    logger.warning("Warning message")

    output = capsys.readouterr().err

    assert "Debug message" not in output
    assert "Info message" not in output
    assert "Warning message" in output


def test_setup_debug_level(
    logger_name,
    capsys,
    cleanup_logger,
):
    logger = setup_logging(
        logger_name=logger_name,
        level="DEBUG",
        console=True,
        file=False,
    )

    logger.debug("Debug enabled")

    output = capsys.readouterr().err

    assert "Debug enabled" in output


def test_setup_creates_log_directory(
    logger_name,
    tmp_path,
    cleanup_logger,
):
    log_dir = tmp_path / "nested" / "logs"

    setup_logging(
        logger_name=logger_name,
        console=False,
        file=True,
        log_dir=log_dir,
    )

    assert log_dir.exists()


def test_setup_repeated_initialization(
    logger_name,
    tmp_path,
    cleanup_logger,
):
    setup_logging(
        logger_name=logger_name,
        console=True,
        file=True,
        log_dir=tmp_path,
    )

    logger = setup_logging(
        logger_name=logger_name,
        console=True,
        file=True,
        log_dir=tmp_path,
    )

    managed_handlers = [
        handler
        for handler in logger.handlers
        if getattr(
            handler,
            "_aether_managed_handler",
            False,
        )
    ]

    assert len(managed_handlers) == 2


def test_shutdown_logging(logger_name, tmp_path):
    logger = setup_logging(
        logger_name=logger_name,
        console=True,
        file=True,
        log_dir=tmp_path,
    )

    shutdown_logging(logger_name)

    managed_handlers = [
        handler
        for handler in logger.handlers
        if getattr(
            handler,
            "_aether_managed_handler",
            False,
        )
    ]

    assert managed_handlers == []


def test_shutdown_preserves_external_handler(
    logger_name,
    tmp_path,
):
    logger = logging.getLogger(logger_name)

    external_handler = logging.NullHandler()
    logger.addHandler(external_handler)

    try:
        setup_logging(
            logger_name=logger_name,
            console=True,
            file=True,
            log_dir=tmp_path,
        )

        shutdown_logging(logger_name)

        assert external_handler in logger.handlers

    finally:
        logger.removeHandler(external_handler)
        external_handler.close()
        shutdown_logging(logger_name)


def test_file_rotation(logger_name, tmp_path, cleanup_logger):
    logger = setup_logging(
        logger_name=logger_name,
        console=False,
        file=True,
        log_dir=tmp_path,
        max_bytes=100,
        backup_count=2,
    )

    for index in range(20):
        logger.info("Rotation test message %s", index)

    shutdown_logging(logger_name)

    log_files = list(tmp_path.glob("aether.log*"))

    assert len(log_files) > 1


def test_invalid_log_level():
    with pytest.raises(ValueError):
        setup_logging(
            level="INVALID_LEVEL",
            console=False,
            file=False,
            logger_name="aether.test.invalid",
        )


def test_invalid_filename():
    with pytest.raises(ValueError):
        setup_logging(
            filename="../outside.log",
            console=False,
            file=True,
            logger_name="aether.test.invalid.filename",
        )


def test_invalid_max_bytes():
    with pytest.raises(ValueError):
        setup_logging(
            max_bytes=-1,
            console=False,
            file=False,
            logger_name="aether.test.invalid.bytes",
        )


def test_invalid_backup_count():
    with pytest.raises(ValueError):
        setup_logging(
            backup_count=-1,
            console=False,
            file=False,
            logger_name="aether.test.invalid.backup",
        )


def test_invalid_console_type():
    with pytest.raises(TypeError):
        setup_logging(
            console=1,
            file=False,
            logger_name="aether.test.invalid.console",
        )


def test_propagation_disabled_by_default(
    logger_name,
    cleanup_logger,
):
    logger = setup_logging(
        logger_name=logger_name,
        console=False,
        file=False,
    )

    assert logger.propagate is False


def test_unfiltered_propagation_rejected(
    logger_name,
):
    logger = logging.getLogger(logger_name)

    original_level = logger.level
    original_propagate = logger.propagate

    try:
        with pytest.raises(ValueError, match="Unfiltered log propagation"):
            setup_logging(
                logger_name=logger_name,
                console=False,
                file=False,
                propagate=True,
            )

        # 拒绝操作不能修改 Logger 原有配置。
        assert logger.level == original_level
        assert logger.propagate == original_propagate

    finally:
        shutdown_logging(logger_name)


def test_unfiltered_propagation_explicitly_allowed(
    logger_name,
    cleanup_logger,
):
    logger = setup_logging(
        logger_name=logger_name,
        console=False,
        file=False,
        propagate=True,
        allow_unfiltered_propagation=True,
    )

    assert logger.propagate is True


def test_allow_unfiltered_propagation_requires_boolean(
    logger_name,
):
    with pytest.raises(TypeError):
        setup_logging(
            logger_name=logger_name,
            console=False,
            file=False,
            allow_unfiltered_propagation=1,
        )