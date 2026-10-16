"""Respond to a verified Work Object click with auth or file details."""

import logging
from collections.abc import Awaitable, Callable
from urllib.parse import urlsplit

from slack_sdk.web.async_client import AsyncWebClient

from slack_parquet_viewer.auth.viewer_sessions import ViewerCapacityError, ViewerSessions
from slack_parquet_viewer.domain.work_object_open import WorkObjectOpen
from slack_parquet_viewer.slack.file_access import (
    SlackFileAccessDenied,
    SlackFileLookupUnavailable,
    SlackUserReauthorizationRequired,
    UnsupportedSlackFile,
)
from slack_parquet_viewer.slack.present_file_details import present_checked_file_details
from slack_parquet_viewer.slack.work_object_details import InvalidFileCard, require_file_card

type UserTokenLookup = Callable[[str, str], Awaitable[str | None]]
type AuthUrlBuilder = Callable[[WorkObjectOpen], Awaitable[str]]
type UserClientFactory = Callable[[str], AsyncWebClient]
_LOGGER = logging.getLogger(__name__)


def make_work_object_handler(
    *,
    user_token_for: UserTokenLookup,
    auth_url_for: AuthUrlBuilder,
    bot_client: AsyncWebClient,
    sessions: ViewerSessions,
    viewer_origin: str,
    user_client_factory: UserClientFactory = AsyncWebClient,
) -> Callable[[WorkObjectOpen], Awaitable[None]]:
    """Build a callback that prompts for user auth or presents checked file details.

    The caller must verify Slack's HTTP signature before invoking the callback.
    Token lookup and auth URL generation must use server-owned state.
    """

    async def on_open(opened: WorkObjectOpen) -> None:
        """Show an auth prompt or a checked file preview to the clicking user."""
        try:
            require_file_card(opened, viewer_origin)
        except InvalidFileCard:
            await _present_error(bot_client, opened.trigger_id, "not_found")
            _LOGGER.info("work_object_open card_mismatch_presented")
            return
        user_token = await user_token_for(opened.team_id, opened.user_id)
        if user_token is None:
            await _present_auth_prompt(bot_client, opened, auth_url_for)
            _LOGGER.info("work_object_open auth_prompt_presented")
            return
        try:
            await present_checked_file_details(
                opened,
                user_client=user_client_factory(user_token),
                bot_client=bot_client,
                sessions=sessions,
                viewer_origin=viewer_origin,
            )
            _LOGGER.info("work_object_open preview_presented")
        except SlackFileAccessDenied:
            await _present_error(bot_client, opened.trigger_id, "restricted")
            _LOGGER.info("work_object_open access_denied_presented")
        except SlackUserReauthorizationRequired:
            await _present_auth_prompt(bot_client, opened, auth_url_for)
            _LOGGER.info("work_object_open reauthorization_presented")
        except UnsupportedSlackFile:
            await _present_error(bot_client, opened.trigger_id, "custom", "This file cannot be previewed as Parquet.")
            _LOGGER.info("work_object_open unsupported_file_presented")
        except (SlackFileLookupUnavailable, ViewerCapacityError):
            await _present_error(bot_client, opened.trigger_id, "internal_error")
            _LOGGER.info("work_object_open unavailable_presented")

    return on_open


async def _present_auth_prompt(client: AsyncWebClient, opened: WorkObjectOpen, auth_url_for: AuthUrlBuilder) -> None:
    """Ask Slack to send this user through the app's authorization flow."""
    auth_url = await auth_url_for(opened)
    _require_https_auth_url(auth_url)
    await client.api_call(
        "entity.presentDetails",
        json={"trigger_id": opened.trigger_id, "user_auth_required": True, "user_auth_url": auth_url},
    )


async def _present_error(client: AsyncWebClient, trigger_id: str, status: str, message: str | None = None) -> None:
    """Tell Slack why a checked file could not be shown."""
    error: dict[str, str] = {"status": status}
    if message is not None:
        error["custom_title"] = "File preview unavailable"
        error["custom_message"] = message
    await client.api_call("entity.presentDetails", json={"trigger_id": trigger_id, "error": error})


def _require_https_auth_url(url: str) -> None:
    """Reject an OAuth prompt URL that could send a user to an unsafe scheme."""
    try:
        parts = urlsplit(url)
        valid = (
            parts.scheme == "https"
            and parts.hostname is not None
            and parts.username is None
            and parts.password is None
            and not parts.fragment
        )
    except ValueError as error:
        raise ValueError("User authorization URL must use HTTPS") from error
    if not valid:
        raise ValueError("User authorization URL must use HTTPS")
