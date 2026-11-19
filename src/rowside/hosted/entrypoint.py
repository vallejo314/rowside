"""Load host-owned settings for the local hosted-flow pilot."""

import os
from pathlib import Path

from fastapi import FastAPI

from rowside.hosted.app import create_hosted_app
from rowside.hosted.config import hosted_config_from_env
from rowside.logging_config import configure_console_logging
from rowside.settings import DEFAULT_FRONTEND_DIST

ROOT = Path(__file__).resolve().parents[3]


def create_app_from_env() -> FastAPI:
    """Build the API from validated environment settings.

    The launcher supplies fresh local signing and supervisor secrets. No
    development credentials are read from a repository file here.
    """
    configure_console_logging("API")
    config = hosted_config_from_env(os.environ, workspace_root=ROOT)
    return create_hosted_app(config, frontend_dist=Path(os.environ.get("ROWSIDE_FRONTEND_DIST", DEFAULT_FRONTEND_DIST)))
