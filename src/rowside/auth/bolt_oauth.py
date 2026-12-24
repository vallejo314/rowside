"""Per-user Slack Bolt OAuth setup and token lookup for `files:read` grants.

Configures Bolt's local SQLite OAuth flow (`create_bolt_user_oauth`,
`BoltUserOAuth`, `oauth_response_headers`) and filters temporary authorization
codes out of Bolt's exchange-failure logs.
"""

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
        """Build the `/slack/install?team=<team_id>` authorization URL for `opened`."""
        return f"{self._origin}{self.flow.install_path}?{urlencode({'team': opened.team_id})}"

    async def user_token_for(self, team_id: str, user_id: str) -> str | None:
        """Return the stored user token for `(team_id, user_id)` if it includes `files:read`.

        Looks up workspace-only (non-enterprise) Bolt installations and verifies
        that the stored `team_id`, `user_id`, and `files:read` scope all match,
        returning `None` otherwise.
        """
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
    """Configure Bolt's `files:read` OAuth flow backed by local SQLite stores.

    Configures `/slack/install` (direct redirect; install page disabled) and
    `/slack/oauth_redirect` with a 600-second state TTL and a log filter that
    strips temporary OAuth codes from exchange-failure messages. Rejects grants
    missing `files:read` before saving; successful callbacks redirect (303) to
    `/slack/auth/complete` so the temporary code leaves the browser URL, and
    failures return a generic HTTP 400.

    Args:
        client_id: Slack app client ID (must be non-empty).
        client_secret: Slack app client secret, kept on the API host (must be
            non-empty).
        viewer_origin: Plain HTTPS origin (default port 443, no non-root path,
            query, fragment, or credentials) used for the OAuth redirect.
        database: SQLite file path for OAuth state and installations; its
            parent directory must already exist.
        slack_client: Optional `AsyncWebClient` override for OAuth API calls.
        max_pending_states: Positive cap on concurrent pending OAuth states.

    Returns:
        Configured `BoltUserOAuth` wrapper with Work Object lookup helpers.

    Raises:
        ValueError: If `viewer_origin`, client credentials, `database.parent`,
            or `max_pending_states` is invalid.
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
    """Return a fresh `Cache-Control: no-store` and `Referrer-Policy: no-referrer` dict."""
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
