"""Show project diagnostics in the hosted pilot's terminal."""

import logging


def configure_console_logging() -> None:
    """Print project messages without enabling URL-bearing HTTP access logs."""
    logger = logging.getLogger("slack_parquet_viewer")
    if not any(handler.get_name() == "spv-console" for handler in logger.handlers):
        handler = logging.StreamHandler()
        handler.set_name("spv-console")
        handler.setFormatter(logging.Formatter("%(asctime)s %(levelname)s %(name)s %(message)s"))
        logger.addHandler(handler)
    logger.setLevel(logging.INFO)
    logger.propagate = False
