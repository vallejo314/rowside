"""Register Work Object opens with Bolt's Events API dispatcher."""

import logging
from collections.abc import Awaitable, Callable
from typing import Any

from slack_bolt.async_app import AsyncApp
from slack_bolt.authorization import AuthorizeResult
from slack_bolt.authorization.async_authorize import AsyncAuthorize
from slack_bolt.context.async_context import AsyncBoltContext
from slack_sdk.errors import SlackApiError

from slack_parquet_viewer.auth.bolt_oauth import BoltUserOAuth
from slack_parquet_viewer.domain.work_object_open import WorkObjectOpen
from slack_parquet_viewer.slack.work_object_open import InvalidWorkObjectEvent, parse_work_object_open_from_bolt

_LOGGER = logging.getLogger(__name__)


def create_work_object_bolt_app(
    *,
    signing_secret: str,
    bot_token: str,
    team_id: str,
    oauth: BoltUserOAuth,
    on_open: Callable[[WorkObjectOpen], Awaitable[None]],
    process_before_response: bool = False,
) -> AsyncApp:
    """Let Bolt verify, acknowledge, and dispatch one workspace's file clicks.

    Args:
        signing_secret: Slack signing secret for HTTP request verification.
        bot_token: Existing bot token used for this workspace's event context.
        team_id: Workspace allowed to invoke the local pilot.
        oauth: Bolt flow shared with the app's OAuth routes.
        on_open: Callback that checks file access and presents details.
        process_before_response: Wait for the callback before ACK; by default, Bolt ACKs first and runs the listener.

    Returns:
        A Bolt app with the Work Object event listener registered.
    """
    if not signing_secret or not bot_token or not team_id:
        raise ValueError("Slack signing secret, bot token, and team ID are required")
    app = AsyncApp(
        signing_secret=signing_secret,
        oauth_flow=oauth.flow,
        # Bolt accepts an AsyncAuthorize whose result is None for another workspace.
        authorize=_SingleWorkspaceAuthorize(team_id, bot_token),  # type: ignore[arg-type]
        process_before_response=process_before_response,
    )

    @app.event("entity_details_requested")
    async def open_details(body: dict[str, Any]) -> None:
        """Pass Bolt-verified click context to the file-access handler."""
        _LOGGER.info("work_object_open received")
        try:
            opened = parse_work_object_open_from_bolt(body)
        except InvalidWorkObjectEvent:
            _LOGGER.warning("work_object_open invalid_payload")
            return
        try:
            await on_open(opened)
        except SlackApiError as error:
            code = error.response.get("error")
            _LOGGER.error("work_object_open slack_api_error=%s", code if isinstance(code, str) else "unknown")
            raise
        except Exception as error:
            _LOGGER.error("work_object_open handler_failed error_type=%s", type(error).__name__)
            raise

    return app


class _SingleWorkspaceAuthorize(AsyncAuthorize):
    """Give Bolt the pilot bot token only for its configured workspace."""

    def __init__(self, team_id: str, bot_token: str) -> None:
        self._team_id = team_id
        self._bot_token = bot_token

    async def __call__(
        self,
        *,
        context: AsyncBoltContext,
        enterprise_id: str | None,
        team_id: str | None,
        user_id: str | None,
        actor_enterprise_id: str | None = None,
        actor_team_id: str | None = None,
        actor_user_id: str | None = None,
    ) -> AuthorizeResult | None:
        """Reject another workspace before Bolt invokes a listener."""
        if team_id != self._team_id:
            return None
        return AuthorizeResult(enterprise_id=enterprise_id, team_id=team_id, bot_token=self._bot_token)
