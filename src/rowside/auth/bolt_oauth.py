"""Configure Bolt's OAuth flow for per-user Slack file access."""

import logging
from pathlib import Path
from urllib.parse import urlencode, urlsplit

from slack_bolt.error import BoltError
from slack_bolt.oauth.async_callback_options import AsyncCallbackOptions, AsyncFailureArgs, AsyncSuccessArgs
from slack_bolt.oauth.async_oauth_flow import AsyncOAuthFlow
from slack_bolt.oauth.async_oauth_settings import AsyncOAuthSettings
from slack_bolt.request.async_request import AsyncBoltRequest
from slack_bolt.response import BoltResponse
from slack_sdk.oauth.installation_store import Installation
from slack_sdk.web.async_client import AsyncWebClient

from rowside.auth.bolt_installation_store import AsyncSQLiteInstallationStore
from rowside.auth.bolt_state_store import DEFAULT_MAX_PENDING_OAUTH_STATES, BoundedSQLiteOAuthStateStore
from rowside.domain.work_object_open import WorkObjectOpen

_STATE_TTL_SECONDS = 600


class BoltUserOAuth:
    """Adapt Bolt's stored user installations to Work Object file clicks.

    The SQLite stores support a single-instance, workspace-only pilot without
    token rotation. Multiple API replicas need protected shared stores.
    """

    def __init__(self, flow: AsyncOAuthFlow, viewer_origin: str) -> None:
        """Keep one Bolt flow and the public origin used in its auth prompt."""
        self.flow = flow
        self._origin = _validated_origin(viewer_origin)

    async def auth_url_for(self, opened: WorkObjectOpen) -> str:
        """Send the clicking user to Bolt's installation route for their team."""
        return f"{self._origin}{self.flow.install_path}?{urlencode({'team': opened.team_id})}"

    async def user_token_for(self, team_id: str, user_id: str) -> str | None:
        """Find a user grant stored by Bolt for this workspace and actor."""
        installation = await self.flow.settings.installation_store.async_find_installation(
            enterprise_id=None,
            team_id=team_id,
            user_id=user_id,
            is_enterprise_install=False,
        )
        if (
            installation is None
            or installation.team_id != team_id
            or installation.user_id != user_id
            or not _has_file_read_grant(installation)
        ):
            return None
        return installation.user_token


class _OAuthCodeFilter(logging.Filter):
    """Remove authorization codes from Bolt's exchange-failure log message."""

    def filter(self, record: logging.LogRecord) -> bool:
        """Keep the failure category while removing the temporary code."""
        if record.getMessage().startswith("Failed to fetch oauth.v2.access result with code:"):
            record.msg = "Slack OAuth code exchange failed"
            record.args = ()
        return True


class _FileReadOAuthFlow(AsyncOAuthFlow):
    """Reject grants without user file access before Bolt saves them."""

    async def store_installation(self, request: AsyncBoltRequest, installation: Installation) -> None:
        """Check the user grant and normalize missing bot scopes for SQLite."""
        if not _has_file_read_grant(installation):
            raise BoltError("Slack did not grant user file access")
        if installation.bot_scopes is None:
            installation.bot_scopes = []
        await super().store_installation(request, installation)


def create_bolt_user_oauth(
    *,
    client_id: str,
    client_secret: str,
    viewer_origin: str,
    database: Path,
    slack_client: AsyncWebClient | None = None,
    max_pending_states: int = DEFAULT_MAX_PENDING_OAUTH_STATES,
) -> BoltUserOAuth:
    """Set up Bolt's OAuth handshake and SQLite stores for a local pilot.

    Args:
        client_id: Slack app client ID.
        client_secret: Slack app client secret, kept on the API host.
        viewer_origin: HTTPS origin registered for the OAuth redirect.
        database: Private SQLite path for OAuth state and installation data.
        slack_client: Optional client for Slack OAuth API calls.
        max_pending_states: Maximum live OAuth states accepted in this process.

    Returns:
        Bolt OAuth flow with Work Object token lookup helpers.
    """
    origin = _validated_origin(viewer_origin)
    if not client_id or not client_secret:
        raise ValueError("Slack OAuth client credentials are required")
    if not database.parent.is_dir():
        raise ValueError("Slack OAuth database parent directory does not exist")
    logger = logging.getLogger("rowside.auth.bolt_oauth")
    if not any(isinstance(filter_, _OAuthCodeFilter) for filter_ in logger.filters):
        logger.addFilter(_OAuthCodeFilter())
    settings = AsyncOAuthSettings(
        client_id=client_id,
        client_secret=client_secret,
        scopes=[],
        user_scopes=["files:read"],
        redirect_uri=f"{origin}/slack/oauth_redirect",
        install_path="/slack/install",
        install_page_rendering_enabled=False,
        redirect_uri_path="/slack/oauth_redirect",
        installation_store=AsyncSQLiteInstallationStore(database=str(database), client_id=client_id),
        state_store=BoundedSQLiteOAuthStateStore(
            database=str(database), expiration_seconds=_STATE_TTL_SECONDS, max_pending=max_pending_states
        ),
        callback_options=AsyncCallbackOptions(success=_oauth_success, failure=_oauth_failure),
        state_expiration_seconds=_STATE_TTL_SECONDS,
        logger=logger,
    )
    flow = _FileReadOAuthFlow(settings=settings, client=slack_client or AsyncWebClient(), logger=logger)
    return BoltUserOAuth(flow, origin)


def oauth_response_headers() -> dict[str, str]:
    """Return fresh privacy headers for an OAuth response."""
    return {"Cache-Control": "no-store", "Referrer-Policy": "no-referrer"}


async def _oauth_success(_args: AsyncSuccessArgs) -> BoltResponse:
    """Remove the temporary Slack code from the final browser URL."""
    return BoltResponse(status=303, headers={**oauth_response_headers(), "Location": "/slack/auth/complete"})


async def _oauth_failure(_args: AsyncFailureArgs) -> BoltResponse:
    """Show a generic failure without exposing OAuth request details."""
    return BoltResponse(
        status=400,
        body="Slack authorization could not be completed. Return to Slack and try again.",
        headers={**oauth_response_headers()},
    )


def _validated_origin(origin: str) -> str:
    """Require a plain HTTPS origin for Slack's OAuth redirect."""
    try:
        parts = urlsplit(origin)
        valid = (
            parts.scheme == "https"
            and parts.hostname is not None
            and parts.path in ("", "/")
            and not parts.query
            and not parts.fragment
            and parts.username is None
            and parts.password is None
            and parts.port in (None, 443)
        )
    except ValueError as error:
        raise ValueError("Slack OAuth viewer origin must be a plain HTTPS origin") from error
    if not valid:
        raise ValueError("Slack OAuth viewer origin must be a plain HTTPS origin")
    return origin.rstrip("/")


def _has_file_read_grant(installation: Installation) -> bool:
    """Require a user token and the file-read scope before saving or using a grant."""
    return bool(
        installation.user_token
        and installation.user_scopes
        and "files:read" in {scope.strip() for scope in installation.user_scopes}
    )
