"""Bolt Events API app factory (`create_work_object_bolt_app`) for Slack Work Object clicks.

Restricts event authorization to one configured workspace, parses
`entity_details_requested` payloads, and dispatches verified clicks to the
caller's handler without logging tokens or raw event bodies.
"""

import logging
from collections.abc import Awaitable, Callable

from slack_bolt.async_app import AsyncApp
from slack_bolt.authorization import AuthorizeResult
from slack_bolt.authorization.async_authorize import AsyncAuthorize
from slack_bolt.context.async_context import AsyncBoltContext
from slack_sdk.errors import SlackApiError

from rowside.auth.bolt_oauth import BoltUserOAuth
from rowside.domain.work_object_open import WorkObjectOpen
from rowside.slack.responses import error_code
from rowside.slack.work_object_open import InvalidWorkObjectEventError, parse_work_object_open_from_bolt

_LOGGER = logging.getLogger(__name__)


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


def create_work_object_bolt_app(
    *,
    signing_secret: str,
    bot_token: str,
    team_id: str,
    oauth: BoltUserOAuth,
    on_open: Callable[[WorkObjectOpen], Awaitable[None]],
    process_before_response: bool = False,
) -> AsyncApp:
    """Build a single-workspace Bolt `AsyncApp` for Work Object `entity_details_requested` events.

    Shares `oauth.flow` with the app's OAuth routes and authorizes only events
    for `team_id`, rejecting other workspaces before listener execution. Invalid
    payloads log a warning and return early; handler failures log only the
    Slack API error code or exception class name and re-raise. Set
    `process_before_response=True` to wait for `on_open` before ACKing Slack
    (by default Bolt ACKs first).

    Raises:
        ValueError: If `signing_secret`, `bot_token`, or `team_id` is empty.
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
    async def open_details(body: dict[str, object]) -> None:
        """Pass Bolt-verified click context to the file-access handler."""
        _LOGGER.info("work_object_open received")
        try:
            opened = parse_work_object_open_from_bolt(body)
        except InvalidWorkObjectEventError:
            _LOGGER.warning("work_object_open invalid_payload")
            return
        try:
            await on_open(opened)
        except SlackApiError as error:
            code = error_code(error.response)
            _LOGGER.error("work_object_open slack_api_error=%s", code if code is not None else "unknown")
            raise
        except Exception as error:
            _LOGGER.error("work_object_open handler_failed error_type=%s", type(error).__name__)
            raise

    return app
