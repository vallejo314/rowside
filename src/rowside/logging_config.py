"""Console logging setup (`configure_console_logging`) for Rowside services.

Configures one formatted stream handler on the `rowside` logger and leaves
`uvicorn.access` untouched; Uvicorn launchers still need `--no-access-log` so
request URLs carrying OAuth codes or single-use viewer tickets aren't logged.
"""

import logging


def configure_console_logging(service: str | None = None) -> None:
    """Set up console logging for Rowside without adding duplicate handlers.

    Adds a named `spv-console` handler to the `rowside` logger at `INFO` level
    with `propagate = False` so messages aren't printed twice through the root
    logger. Calling this again updates the formatter in place.

    When `service` is passed, existing `uvicorn` handlers get the `[<service>] `
    prefix and `logging.basicConfig` configures the root logger if it has no
    handlers yet. Leaves `uvicorn.access` untouched, so callers starting
    Uvicorn must still pass `--no-access-log` to avoid logging URL secrets.

    Args:
        service: Process label prefixed to each log line (such as `"api"` or
            `"supervisor"`). Pass `None` to skip the prefix and keep Uvicorn
            and root logging unchanged.

    Example:
        Without a service label:

            2026-12-16 14:05:12,345 INFO rowside.hosted.app work_object_open status=ok

        With `service="api"`:

            [api] 2026-12-16 14:05:12,345 INFO rowside.hosted.app work_object_open status=ok
            [api] INFO: Uvicorn running on http://127.0.0.1:8000
    """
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
