"""Assemble one workspace's Slack ingress and viewer credentials."""

from fastapi import FastAPI
from slack_sdk.web.async_client import AsyncWebClient

from slack_parquet_viewer.auth.api import create_viewer_auth_router
from slack_parquet_viewer.auth.bolt_oauth import create_bolt_user_oauth
from slack_parquet_viewer.auth.slack_oauth_api import create_slack_oauth_router
from slack_parquet_viewer.auth.viewer_sessions import ViewerSessions
from slack_parquet_viewer.hosted.config import HostedPilotConfig
from slack_parquet_viewer.slack.bolt_events import create_work_object_bolt_app
from slack_parquet_viewer.slack.events_api import create_slack_events_router
from slack_parquet_viewer.slack.work_object_handler import UserClientFactory, make_work_object_handler


def create_hosted_app(
    config: HostedPilotConfig,
    *,
    oauth_client: AsyncWebClient | None = None,
    bot_client: AsyncWebClient | None = None,
    user_client_factory: UserClientFactory = AsyncWebClient,
) -> FastAPI:
    """Wire Slack OAuth, signed Work Object events, and viewer sessions.

    Args:
        config: Validated single-workspace settings and host-owned secrets.
        oauth_client: Optional Slack client for the OAuth code exchange.
        bot_client: Optional Slack client for per-click details responses.
        user_client_factory: Builds a user-token client for file access checks.

    Returns:
        A FastAPI app whose routes share one OAuth store and viewer-session store.
    """
    oauth = create_bolt_user_oauth(
        client_id=config.client_id,
        client_secret=config.client_secret.get_secret_value(),
        viewer_origin=config.viewer_origin,
        database=config.oauth_database,
        slack_client=oauth_client,
    )
    sessions = ViewerSessions(config.viewer_signing_key.get_secret_value())
    bot_token = config.bot_token.get_secret_value()
    handler = make_work_object_handler(
        user_token_for=oauth.user_token_for,
        auth_url_for=oauth.auth_url_for,
        bot_client=bot_client if bot_client is not None else AsyncWebClient(token=bot_token),
        sessions=sessions,
        viewer_origin=config.viewer_origin,
        user_client_factory=user_client_factory,
    )
    bolt_app = create_work_object_bolt_app(
        signing_secret=config.signing_secret.get_secret_value(),
        bot_token=bot_token,
        team_id=config.team_id,
        oauth=oauth,
        on_open=handler,
    )
    app = FastAPI(title="Slack Parquet Viewer")
    app.include_router(create_slack_events_router(bolt_app))
    app.include_router(create_slack_oauth_router(oauth))
    app.include_router(create_viewer_auth_router(sessions))
    return app
