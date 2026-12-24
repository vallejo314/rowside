"""Uvicorn ASGI entrypoint (`create_app_from_env`) for the hosted Rowside API.

Bootstraps `[API]` console logging and constructs the FastAPI app from
environment variables supplied by the launcher (`scripts/hosted_demo.py`).
"""

import os
from pathlib import Path

from fastapi import FastAPI

from rowside.hosted.app import create_hosted_app
from rowside.hosted.config import hosted_config_from_env
from rowside.logging_config import configure_console_logging
from rowside.settings import DEFAULT_FRONTEND_DIST

ROOT = Path(__file__).resolve().parents[3]


def create_app_from_env() -> FastAPI:
    """Build the hosted FastAPI app from `os.environ`.

    Configures `[API]` console logging, parses `HostedPilotConfig` against the
    repository root, and serves built frontend assets from
    `ROWSIDE_FRONTEND_DIST` (defaulting to `DEFAULT_FRONTEND_DIST`). The
    launcher supplies runtime secrets and `--no-access-log`; no credentials are
    read from repository files here.
    """
    configure_console_logging("API")
    config = hosted_config_from_env(os.environ, workspace_root=ROOT)
    return create_hosted_app(config, frontend_dist=Path(os.environ.get("ROWSIDE_FRONTEND_DIST", DEFAULT_FRONTEND_DIST)))
