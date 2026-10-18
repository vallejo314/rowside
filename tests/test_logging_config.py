"""Check that the hosted console logger is bounded to one handler."""

import logging

from rowside.logging_config import configure_console_logging


def test_console_logging_is_idempotent() -> None:
    logger = logging.getLogger("rowside")
    handlers = logger.handlers[:]
    level = logger.level
    propagate = logger.propagate
    try:
        configure_console_logging()
        configure_console_logging()
        assert sum(handler.get_name() == "spv-console" for handler in logger.handlers) == 1
        assert logger.level == logging.INFO
        assert logger.propagate is False
    finally:
        for handler in logger.handlers:
            if handler not in handlers:
                handler.close()
        logger.handlers = handlers
        logger.setLevel(level)
        logger.propagate = propagate
