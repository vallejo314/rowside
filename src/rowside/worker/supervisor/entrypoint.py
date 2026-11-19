"""Load the private Docker supervisor for the local hosted-flow pilot."""

import os
from pathlib import Path

from fastapi import FastAPI

from rowside.domain.db_resource import load_database_resources
from rowside.domain.worker_limits import worker_limits_from_env
from rowside.logging_config import configure_console_logging
from rowside.settings import DEFAULT_PRIVATE_FILE_ROOT
from rowside.worker.container.runtime import DEFAULT_PG_WORKER_IMAGE, DEFAULT_WORKER_IMAGE
from rowside.worker.db_supervisor import DatabaseWorkerSupervisor
from rowside.worker.supervisor.api import create_supervisor_app
from rowside.worker.supervisor.manager import WorkerSupervisor

ROOT = Path(__file__).resolve().parents[4]


def create_app_from_env() -> FastAPI:
    """Start a supervisor with no Slack credentials or public file routes."""
    configure_console_logging("Supervisor")
    root = Path(os.environ.get("ROWSIDE_PRIVATE_FILE_ROOT", DEFAULT_PRIVATE_FILE_ROOT))
    image = os.environ.get("ROWSIDE_WORKER_IMAGE", DEFAULT_WORKER_IMAGE)
    limits = worker_limits_from_env(os.environ)
    supervisor = WorkerSupervisor(root, image=image, limits=limits)
    resources = load_database_resources(
        ROOT, Path(os.environ["ROWSIDE_DB_RESOURCES_FILE"]) if os.environ.get("ROWSIDE_DB_RESOURCES_FILE") else None
    )
    database_supervisor = DatabaseWorkerSupervisor(
        resources, root=ROOT, image=os.environ.get("ROWSIDE_PG_WORKER_IMAGE", DEFAULT_PG_WORKER_IMAGE), limits=limits
    )
    app = create_supervisor_app(
        supervisor, api_token=os.environ["ROWSIDE_SUPERVISOR_API_TOKEN"], database_supervisor=database_supervisor
    )
    app.state.db_resources = resources
    return app
