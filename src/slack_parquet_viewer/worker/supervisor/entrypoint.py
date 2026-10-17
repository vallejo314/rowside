"""Load the private Docker supervisor for the local hosted-flow pilot."""

import os
from pathlib import Path

from fastapi import FastAPI

from slack_parquet_viewer.domain.worker_limits import worker_limits_from_env
from slack_parquet_viewer.logging_config import configure_console_logging
from slack_parquet_viewer.worker.container.runtime import DEFAULT_WORKER_IMAGE
from slack_parquet_viewer.worker.supervisor.api import create_supervisor_app
from slack_parquet_viewer.worker.supervisor.manager import WorkerSupervisor


def create_app_from_env() -> FastAPI:
    """Start a supervisor with no Slack credentials or public file routes."""
    configure_console_logging()
    root = Path(os.environ.get("SPV_PRIVATE_FILE_ROOT", "data/hosted-files"))
    image = os.environ.get("SPV_WORKER_IMAGE", DEFAULT_WORKER_IMAGE)
    supervisor = WorkerSupervisor(root, image=image, limits=worker_limits_from_env(os.environ))
    return create_supervisor_app(supervisor, api_token=os.environ["SPV_SUPERVISOR_API_TOKEN"])
