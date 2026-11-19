"""Show project diagnostics in the hosted pilot's terminal."""

import logging


def configure_console_logging(service: str | None = None) -> None:
    """Label project and server messages without enabling HTTP access logs."""
    prefix = f"[{service}] " if service is not None else ""
    logger = logging.getLogger("rowside")
    if not any(handler.get_name() == "spv-console" for handler in logger.handlers):
        console = logging.StreamHandler()
        console.set_name("spv-console")
        logger.addHandler(console)
    for handler in logger.handlers:
        if handler.get_name() == "spv-console":
            handler.setFormatter(logging.Formatter(f"{prefix}%(asctime)s %(levelname)s %(name)s %(message)s"))
    logger.setLevel(logging.INFO)
    logger.propagate = False
    if service is not None:
        formatter = logging.Formatter(f"{prefix}%(levelname)s: %(message)s")
        for handler in logging.getLogger("uvicorn").handlers:
            handler.setFormatter(formatter)
        logging.basicConfig(format=f"{prefix}%(levelname)s %(name)s %(message)s")
