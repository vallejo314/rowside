"""Load host-owned settings for the local hosted-flow pilot."""

import os
from pathlib import Path

from fastapi import FastAPI

from rowside.domain.export import DEFAULT_PENDING_EXPORT_MIB
from rowside.domain.worker_limits import worker_limits_from_env
from rowside.hosted.app import create_hosted_app
from rowside.hosted.config import HostedPilotConfig
from rowside.logging_config import configure_console_logging

ROOT = Path(__file__).resolve().parents[3]


def create_app_from_env() -> FastAPI:
    """Build the API from validated environment settings.

    The launcher supplies fresh local signing and supervisor secrets. No
    development credentials are read from a repository file here.
    """
    configure_console_logging()
    config = HostedPilotConfig.model_validate(
        {
            "team_id": os.environ["ROWSIDE_TEAM_ID"],
            "bot_token": os.environ["SLACK_BOT_TOKEN"],
            "signing_secret": os.environ["SLACK_SIGNING_SECRET"],
            "client_id": os.environ["SLACK_CLIENT_ID"],
            "client_secret": os.environ["SLACK_CLIENT_SECRET"],
            "viewer_origin": os.environ["ROWSIDE_PUBLIC_ORIGIN"],
            "viewer_signing_key": bytes.fromhex(os.environ["ROWSIDE_VIEWER_SIGNING_KEY_HEX"]),
            "oauth_database": Path(os.environ.get("ROWSIDE_OAUTH_DATABASE", "data/rowside/oauth.sqlite3")),
            "private_file_root": Path(os.environ.get("ROWSIDE_PRIVATE_FILE_ROOT", "data/rowside/private-files")),
            "state_directory": Path(os.environ.get("ROWSIDE_STATE_DIRECTORY", "data/rowside/viewer-state")),
            "supervisor_url": os.environ["ROWSIDE_SUPERVISOR_URL"],
            "supervisor_api_token": os.environ["ROWSIDE_SUPERVISOR_API_TOKEN"],
            "db_resources_file": os.environ.get("ROWSIDE_DB_RESOURCES_FILE") or None,
            "workspace_root": ROOT,
            "worker_limits": worker_limits_from_env(os.environ),
            "pending_export_mib": os.environ.get("ROWSIDE_PENDING_EXPORT_MIB", DEFAULT_PENDING_EXPORT_MIB),
        }
    )
    return create_hosted_app(config, frontend_dist=Path(os.environ.get("ROWSIDE_FRONTEND_DIST", "frontend/dist")))
