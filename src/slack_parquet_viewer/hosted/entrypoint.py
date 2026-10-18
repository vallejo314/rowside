"""Load host-owned settings for the local hosted-flow pilot."""

import os
from pathlib import Path

from fastapi import FastAPI

from slack_parquet_viewer.domain.export import DEFAULT_PENDING_EXPORT_MIB
from slack_parquet_viewer.domain.worker_limits import worker_limits_from_env
from slack_parquet_viewer.hosted.app import create_hosted_app
from slack_parquet_viewer.hosted.config import HostedPilotConfig
from slack_parquet_viewer.logging_config import configure_console_logging


def create_app_from_env() -> FastAPI:
    """Build the API from validated environment settings.

    The launcher supplies fresh local signing and supervisor secrets. No
    development credentials are read from a repository file here.
    """
    configure_console_logging()
    config = HostedPilotConfig.model_validate(
        {
            "team_id": os.environ["SPV_TEAM_ID"],
            "bot_token": os.environ["SLACK_BOT_TOKEN"],
            "signing_secret": os.environ["SLACK_SIGNING_SECRET"],
            "client_id": os.environ["SLACK_CLIENT_ID"],
            "client_secret": os.environ["SLACK_CLIENT_SECRET"],
            "viewer_origin": os.environ["SPV_PUBLIC_ORIGIN"],
            "viewer_signing_key": bytes.fromhex(os.environ["SPV_VIEWER_SIGNING_KEY_HEX"]),
            "oauth_database": Path(os.environ.get("SPV_OAUTH_DATABASE", "data/hosted-oauth.sqlite3")),
            "private_file_root": Path(os.environ.get("SPV_PRIVATE_FILE_ROOT", "data/hosted-files")),
            "state_directory": Path(os.environ.get("SPV_STATE_DIRECTORY", "data/viewer-state")),
            "supervisor_url": os.environ["SPV_SUPERVISOR_URL"],
            "supervisor_api_token": os.environ["SPV_SUPERVISOR_API_TOKEN"],
            "worker_limits": worker_limits_from_env(os.environ),
            "pending_export_mib": os.environ.get("SPV_PENDING_EXPORT_MIB", DEFAULT_PENDING_EXPORT_MIB),
        }
    )
    return create_hosted_app(config, frontend_dist=Path(os.environ.get("SPV_FRONTEND_DIST", "frontend/dist")))
