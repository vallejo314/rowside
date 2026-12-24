"""Slack Work Object click dispatcher (`create_work_object_handler`, `AuthUrlBuilder`).

Routes verified `entity_details_requested` clicks across database-reader cards,
shared database views, shared file views, and direct file cards, translating
authorization, card, and state errors into Slack `entity.presentDetails`
prompts or error statuses.
"""

import logging
from collections.abc import Awaitable, Callable
from typing import Literal
from urllib.parse import urlsplit

from slack_sdk.web.async_client import AsyncWebClient

from rowside.auth.viewer_sessions import ViewerCapacityError, ViewerSessions
from rowside.domain.db_resource import DatabaseResourceRegistry
from rowside.domain.saved_view import SavedSource
from rowside.domain.viewer_scope import DatabaseViewerScope
from rowside.domain.work_object_open import WorkObjectOpen
from rowside.slack.db_reader_card import (
    DB_READER_REF_TYPE,
    InvalidReaderCardError,
    database_reader_details_metadata,
    require_database_reader_card,
)
from rowside.slack.file_access import (
    SlackFileAccessDeniedError,
    SlackFileLookupUnavailableError,
    SlackUserReauthorizationRequiredError,
    UnsupportedSlackFileError,
    UserClientFactory,
    UserTokenLookup,
)
from rowside.slack.present_file_details import present_checked_file_details
from rowside.slack.shared_views import (
    DB_SHARED_VIEW_REF_TYPE,
    SHARED_VIEW_REF_TYPE,
    present_database_shared_details,
    present_shared_details,
    require_shared_card,
)
from rowside.slack.work_object_details import InvalidFileCardError, require_file_card
from rowside.viewer_state.store import StateDataError, StateNotFoundError, StateStoreClosedError, ViewerStateStore

type AuthUrlBuilder = Callable[[WorkObjectOpen], Awaitable[str]]
type _ErrorStatus = Literal["not_found", "restricted", "internal_error", "custom"]
_LOGGER = logging.getLogger(__name__)


def create_work_object_handler(
    *,
    user_token_for: UserTokenLookup,
    auth_url_for: AuthUrlBuilder,
    bot_client: AsyncWebClient,
    sessions: ViewerSessions,
    viewer_origin: str,
    db_resources: DatabaseResourceRegistry | None = None,
    user_client_factory: UserClientFactory = AsyncWebClient,
    state_store: ViewerStateStore | None = None,
) -> Callable[[WorkObjectOpen], Awaitable[None]]:
    """Build an async `WorkObjectOpen` handler that presents previews, auth prompts, or Slack errors.

    Callers must verify Slack's HTTP signature before invoking the returned
    callback, and `user_token_for` / `auth_url_for` must rely on server-owned
    state. `db_resources` defaults to an empty `DatabaseResourceRegistry`;
    shared database and shared file cards require `state_store`.

    Handles reader, shared-view, and file cards:
    - `DB_READER_REF_TYPE`: verifies the reader card and `db_resources.allowed`,
      then presents a `DatabaseViewerScope` embed.
    - `DB_SHARED_VIEW_REF_TYPE`: delegates to `present_database_shared_details`.
    - `SHARED_VIEW_REF_TYPE` (with `state_store`) and direct `APP_FILE_REF_TYPE`
      file cards: validates the card first, looks up the user's Slack token
      (prompting with an HTTPS-validated URL from `auth_url_for` if missing or
      requiring re-authorization), then presents the checked shared or file
      preview.

    Maps domain/card/access/capacity/store failures into Slack
    `entity.presentDetails` error statuses (`not_found`, `restricted`,
    `custom`, or `internal_error`). Propagates `SlackApiError` from
    `bot_client`'s `entity.presentDetails` calls, and `ValueError` if
    `viewer_origin` is invalid or `auth_url_for` returns an unsafe or
    non-HTTPS URL.
    """
    resources = db_resources if db_resources is not None else DatabaseResourceRegistry()

    async def on_open(opened: WorkObjectOpen) -> None:
        """Show an auth prompt or a checked source preview to the clicking user."""
        if opened.entity_type == DB_READER_REF_TYPE:
            try:
                require_database_reader_card(opened, viewer_origin)
            except InvalidReaderCardError:
                await _present_error(bot_client, opened.trigger_id, "not_found")
                return
            if not resources.allowed(opened.team_id, opened.user_id):
                await _present_error(bot_client, opened.trigger_id, "restricted")
                _LOGGER.info("database_reader_open access_denied")
                return
            try:
                ticket = sessions.issue_launch(
                    DatabaseViewerScope(team_id=opened.team_id, user_id=opened.user_id),
                    opened.launch_context(),
                )
            except ViewerCapacityError:
                await _present_error(bot_client, opened.trigger_id, "internal_error")
                return
            metadata = database_reader_details_metadata(opened, viewer_origin, ticket)
            await bot_client.api_call(
                "entity.presentDetails", json={"trigger_id": opened.trigger_id, "metadata": metadata}
            )
            _LOGGER.info("database_reader_open preview_presented")
            return
        if opened.entity_type == DB_SHARED_VIEW_REF_TYPE:
            if state_store is None:
                await _present_error(bot_client, opened.trigger_id, "not_found")
                return
            try:
                await present_database_shared_details(
                    opened,
                    store=state_store,
                    resources=resources,
                    bot_client=bot_client,
                    sessions=sessions,
                    viewer_origin=viewer_origin,
                )
            except LookupError:
                await _present_error(bot_client, opened.trigger_id, "restricted")
            except (InvalidFileCardError, StateNotFoundError):
                await _present_error(bot_client, opened.trigger_id, "not_found")
            except (ViewerCapacityError, StateDataError, StateStoreClosedError):
                await _present_error(bot_client, opened.trigger_id, "internal_error")
            return
        try:
            if opened.entity_type == SHARED_VIEW_REF_TYPE and state_store is not None:
                source = await state_store.locate_shared_source(opened.team_id, opened.entity_id)
                if not isinstance(source, SavedSource):
                    raise InvalidFileCardError("Shared view has a different source kind")
                require_shared_card(opened, viewer_origin, source.file_id)
            else:
                require_file_card(opened, viewer_origin)
        except (InvalidFileCardError, StateNotFoundError):
            await _present_error(bot_client, opened.trigger_id, "not_found")
            _LOGGER.info("work_object_open card_mismatch_presented")
            return
        except (StateDataError, StateStoreClosedError):
            await _present_error(bot_client, opened.trigger_id, "internal_error")
            _LOGGER.info("work_object_open unavailable_presented")
            return
        user_token = await user_token_for(opened.team_id, opened.user_id)
        if user_token is None:
            await _present_auth_prompt(bot_client, opened, auth_url_for)
            _LOGGER.info("work_object_open auth_prompt_presented")
            return
        try:
            if opened.entity_type == SHARED_VIEW_REF_TYPE and state_store is not None:
                await present_shared_details(
                    opened,
                    store=state_store,
                    user_client=user_client_factory(user_token),
                    bot_client=bot_client,
                    sessions=sessions,
                    viewer_origin=viewer_origin,
                )
            else:
                await present_checked_file_details(
                    opened,
                    user_client=user_client_factory(user_token),
                    bot_client=bot_client,
                    sessions=sessions,
                    viewer_origin=viewer_origin,
                )
            _LOGGER.info("work_object_open preview_presented")
        except SlackFileAccessDeniedError:
            await _present_error(bot_client, opened.trigger_id, "restricted")
            _LOGGER.info("work_object_open access_denied_presented")
        except SlackUserReauthorizationRequiredError:
            await _present_auth_prompt(bot_client, opened, auth_url_for)
            _LOGGER.info("work_object_open reauthorization_presented")
        except UnsupportedSlackFileError:
            await _present_error(bot_client, opened.trigger_id, "custom", "This file cannot be previewed.")
            _LOGGER.info("work_object_open unsupported_file_presented")
        except (SlackFileLookupUnavailableError, ViewerCapacityError, StateDataError, StateStoreClosedError):
            await _present_error(bot_client, opened.trigger_id, "internal_error")
            _LOGGER.info("work_object_open unavailable_presented")

    return on_open


make_work_object_handler = create_work_object_handler


async def _present_auth_prompt(client: AsyncWebClient, opened: WorkObjectOpen, auth_url_for: AuthUrlBuilder) -> None:
    """Ask Slack to send this user through the app's authorization flow."""
    auth_url = await auth_url_for(opened)
    _require_https_auth_url(auth_url)
    await client.api_call(
        "entity.presentDetails",
        json={"trigger_id": opened.trigger_id, "user_auth_required": True, "user_auth_url": auth_url},
    )


async def _present_error(
    client: AsyncWebClient, trigger_id: str, status: _ErrorStatus, message: str | None = None
) -> None:
    """Tell Slack why a checked Work Object could not be shown."""
    error: dict[str, str] = {"status": status}
    if message is not None:
        error["custom_title"] = "File Preview Unavailable"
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
