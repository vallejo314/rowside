"""Shared-view Slack card publisher, URL/card helpers, and recipient detail presenters.

Publishes and renames shared-view thread replies via `SlackViewPublisher`,
builds public card URLs and metadata without SQL or credentials, and verifies
each recipient's current file or database access before presenting details.
"""

import asyncio
from typing import Any
from urllib.parse import quote

from slack_sdk.errors import SlackApiError
from slack_sdk.web.async_client import AsyncWebClient

from rowside.auth.viewer_sessions import ViewerSessions
from rowside.domain.db_resource import DatabaseResourceRegistry, database_scope_key
from rowside.domain.saved_view import DatabaseSavedSource, SavedSource, SavedView
from rowside.domain.viewer_launch import SlackThread, ViewMessage
from rowside.domain.viewer_scope import DatabaseViewerScope, ViewerScope
from rowside.domain.work_object_open import WorkObjectOpen
from rowside.slack.db_reader_card import database_reader_card_metadata
from rowside.slack.file_access import authorize_viewer_file
from rowside.slack.responses import error_code, response_data
from rowside.slack.work_object_details import (
    InvalidFileCardError,
    database_reader_entity_url,
    embed_preview_url,
    file_card_metadata,
    file_entity_url,
)
from rowside.viewer_state.publishing import PublicationError
from rowside.viewer_state.store import ViewerStateStore

SHARED_VIEW_REF_TYPE = "shared_data_view"
DB_SHARED_VIEW_REF_TYPE = "shared_database_view"
_DEFINITE_FAILURES = {
    "not_in_channel",
    "channel_not_found",
    "thread_not_found",
    "cannot_reply_to_message",
    "invalid_auth",
    "token_revoked",
    "account_inactive",
    "missing_scope",
    "not_authed",
    "is_archived",
    "ratelimited",
    "rate_limited",
    "invalid_arguments",
    "invalid_metadata",
    "restricted_action",
    "restricted_action_read_only_channel",
    "restricted_action_thread_locked",
    "restricted_action_non_threadable_channel",
}


class SlackViewPublisher:
    """Bot-backed publisher for creating and renaming shared-view thread replies.

    Expects `client` to be configured without automatic posting retries so
    ambiguous network failures do not create duplicate thread replies. Both
    `post` and `rename` enforce a 15-second timeout.
    """

    def __init__(self, client: AsyncWebClient, viewer_origin: str) -> None:
        """Store a non-retrying bot `client` and caller-validated `viewer_origin` (checked on metadata build)."""
        self._client = client
        self._origin = viewer_origin

    async def post(self, view: SavedView, thread: SlackThread, operation_id: str) -> ViewMessage:
        """Post a non-broadcast plain-text thread reply carrying public shared-view metadata.

        `operation_id` is accepted for publisher protocol compatibility. Raises
        `PublicationError(uncertain=False)` when Slack returns a known definite
        rejection (such as channel, auth, permission, rate-limit, or argument
        errors) and `PublicationError(uncertain=True)` for timeouts, non-`ok`
        responses, malformed replies, or unknown API errors where Slack may
        still have posted the message.
        """
        try:
            async with asyncio.timeout(15):
                response = await self._client.chat_postMessage(
                    channel=thread.channel_id,
                    thread_ts=thread.thread_ts,
                    text=f"Open shared view: {view.name}",
                    mrkdwn=False,
                    reply_broadcast=False,
                    metadata=shared_card_metadata(self._origin, view),
                )
            data = response_data(response)
            if data.get("ok") is not True:
                raise RuntimeError("Slack did not confirm sharing")
            return ViewMessage.model_validate({"channel_id": data.get("channel"), "message_ts": data.get("ts")})
        except SlackApiError as error:
            uncertain = error_code(error.response) not in _DEFINITE_FAILURES
            detail = (
                "Slack did not confirm sharing. Check the thread before retrying."
                if uncertain
                else "Slack could not post the view. Check that the app can reply in this thread, then retry."
            )
            raise PublicationError(detail, uncertain=uncertain) from None
        except Exception:
            raise PublicationError(
                "Slack did not confirm sharing. Check the thread before retrying.", uncertain=True
            ) from None

    async def rename(self, view: SavedView, message: ViewMessage) -> None:
        """Update the original thread reply's title and card metadata via `chat.update`.

        Raises `RuntimeError` if Slack does not confirm `ok=True`; propagates
        `SlackApiError` and `TimeoutError`.
        """
        async with asyncio.timeout(15):
            response = await self._client.chat_update(
                channel=message.channel_id,
                ts=message.message_ts,
                text=f"Open shared view: {view.name}",
                mrkdwn=False,
                metadata=shared_card_metadata(self._origin, view),
            )
        if response_data(response).get("ok") is not True:
            raise RuntimeError("Slack did not confirm the reply update")


def shared_view_url(viewer_origin: str, file_id: str, view_id: str) -> str:
    """Build the canonical shared-view URL `<origin>/files/<file_id>/views/<view_id>`.

    Stable across renames and revisions; raises `ValueError` if `viewer_origin`
    or `file_id` is invalid.
    """
    return f"{file_entity_url(viewer_origin, file_id)}/views/{quote(view_id, safe='')}"


def database_shared_view_url(viewer_origin: str, resource_id: str, view_id: str) -> str:
    """Build the canonical database shared-view URL `<origin>/reader/resources/<resource_id>/views/<view_id>`.

    Raises `ValueError` if `viewer_origin` is invalid.
    """
    reader = database_reader_entity_url(viewer_origin)
    return f"{reader}/resources/{quote(resource_id, safe='')}/views/{quote(view_id, safe='')}"


def shared_card_metadata(viewer_origin: str, view: SavedView) -> dict[str, Any]:
    """Build public unfurl metadata (`{"entities": [...]}`) for a file or database shared view.

    Includes only the view name, canonical URL, `external_ref`, and (for
    database views) engine label and `resource_id`; omits SQL, database
    endpoints, and credentials.
    """
    if isinstance(view.definition.source, DatabaseSavedSource):
        source = view.definition.source
        metadata = database_reader_card_metadata(viewer_origin)
        entity = metadata["entities"][0]
        entity["url"] = database_shared_view_url(viewer_origin, source.resource_id, view.id)
        entity["external_ref"] = {"id": view.id, "type": DB_SHARED_VIEW_REF_TYPE}
        engine_label = "StarRocks" if source.engine == "starrocks" else "PostgreSQL"
        entity["entity_payload"]["attributes"]["title"]["text"] = f"{engine_label} Reader - {view.name}"
        entity["entity_payload"]["custom_fields"] = [
            {"key": "source", "label": "Source", "type": "string", "value": source.resource_id}
        ]
        return metadata
    metadata = file_card_metadata(viewer_origin, view.definition.source.file_id, view.name)
    entity = metadata["entities"][0]
    entity["url"] = shared_view_url(viewer_origin, view.definition.source.file_id, view.id)
    entity["external_ref"] = {"id": view.id, "type": SHARED_VIEW_REF_TYPE}
    return metadata


def require_shared_card(opened: WorkObjectOpen, viewer_origin: str, file_id: str) -> None:
    """Verify `opened` matches `SHARED_VIEW_REF_TYPE` and `shared_view_url(...)`.

    Raises:
        InvalidFileCardError: If entity type or canonical URL mismatches.
        ValueError: If `viewer_origin` or `file_id` is invalid.
    """
    if opened.entity_type != SHARED_VIEW_REF_TYPE or opened.entity_url != shared_view_url(
        viewer_origin, file_id, opened.entity_id
    ):
        raise InvalidFileCardError("Work Object does not match this shared view")


def require_database_shared_card(opened: WorkObjectOpen, viewer_origin: str, resource_id: str) -> None:
    """Verify `opened` matches `DB_SHARED_VIEW_REF_TYPE` and `database_shared_view_url(...)`.

    Raises:
        InvalidFileCardError: If entity type or canonical URL mismatches.
        ValueError: If `viewer_origin` is invalid.
    """
    if opened.entity_type != DB_SHARED_VIEW_REF_TYPE or opened.entity_url != database_shared_view_url(
        viewer_origin, resource_id, opened.entity_id
    ):
        raise InvalidFileCardError("Work Object does not match this shared database view")


async def present_database_shared_details(
    opened: WorkObjectOpen,
    *,
    store: ViewerStateStore,
    resources: DatabaseResourceRegistry,
    bot_client: AsyncWebClient,
    sessions: ViewerSessions,
    viewer_origin: str,
) -> None:
    """Authorize the recipient's database resource access and present a shared database view.

    Caller must have already verified Slack's HTTP signature for `opened`.
    Locates the shared source in `store`, validates the card URL, verifies the
    clicking user's access via `resources.require(...)` and matching engine
    kind, issues a `DatabaseViewerScope` launch ticket carrying `shared_view_id`,
    and calls `entity.presentDetails`. Falls back to generic reader card
    metadata if the shared view was deleted.

    Raises:
        InvalidFileCardError: If the source kind, card URL, or database engine
            does not match.
        ValueError: If `viewer_origin` is invalid.
        LookupError: If the resource is unknown or denied to this user.
        StateNotFoundError: If no shared record exists for `opened.entity_id`.
        StateDataError: If stored viewer state is corrupted.
        StateStoreClosedError: If `store` has been closed.
        ViewerCapacityError: If `sessions` cannot issue another launch ticket.
        SlackApiError: If Slack rejects `entity.presentDetails`.
    """
    source = await store.locate_shared_source(opened.team_id, opened.entity_id)
    if not isinstance(source, DatabaseSavedSource):
        raise InvalidFileCardError("Shared view has a different source kind")
    require_database_shared_card(opened, viewer_origin, source.resource_id)
    resource = resources.require(source.resource_id, opened.team_id, opened.user_id)
    if resource.kind != source.engine:
        raise InvalidFileCardError("Shared view belongs to a different database engine")
    scope = ViewerScope(
        team_id=opened.team_id,
        user_id=opened.user_id,
        file_id=database_scope_key(resource.id, resource.kind),
    )
    target = await store.get_shared(scope, opened.entity_id)
    ticket = sessions.issue_launch(
        DatabaseViewerScope(team_id=opened.team_id, user_id=opened.user_id),
        opened.launch_context(shared_view_id=opened.entity_id),
    )
    metadata = (
        shared_card_metadata(viewer_origin, target.view)
        if target.view
        else database_reader_card_metadata(viewer_origin)
    )
    await _present_shared_card(opened, metadata, ticket=ticket, bot_client=bot_client, viewer_origin=viewer_origin)


async def present_shared_details(
    opened: WorkObjectOpen,
    *,
    store: ViewerStateStore,
    user_client: AsyncWebClient,
    bot_client: AsyncWebClient,
    sessions: ViewerSessions,
    viewer_origin: str,
) -> None:
    """Authorize the recipient's Slack file access and present a shared file view.

    Caller must have already verified Slack's HTTP signature for `opened`.
    Locates the shared file source in `store`, validates the card URL, verifies
    the clicking user's access via `authorize_viewer_file`, issues a
    `ViewerScope` launch ticket carrying `shared_view_id`, and calls
    `entity.presentDetails`. Falls back to the file's filename if the shared
    view was deleted.

    Raises:
        InvalidFileCardError: If the source kind or card URL does not match.
        ValueError: If `viewer_origin` is invalid.
        StateNotFoundError: If no shared record exists for `opened.entity_id`.
        StateDataError: If stored viewer state is corrupted.
        StateStoreClosedError: If `store` has been closed.
        SlackFileAccessDeniedError: If the user token cannot access the file.
        SlackUserReauthorizationRequiredError: If the user token needs re-auth.
        UnsupportedSlackFileError: If the file is external, oversized, or unsupported.
        SlackFileLookupUnavailableError: If Slack cannot verify file access.
        ViewerCapacityError: If `sessions` cannot issue another launch ticket.
        SlackApiError: If Slack rejects `entity.presentDetails`.
    """
    source = await store.locate_shared_source(opened.team_id, opened.entity_id)
    if not isinstance(source, SavedSource):
        raise InvalidFileCardError("Shared view has a different source kind")
    require_shared_card(opened, viewer_origin, source.file_id)
    scope = ViewerScope(team_id=opened.team_id, user_id=opened.user_id, file_id=source.file_id)
    checked = await authorize_viewer_file(scope, user_client)
    target = await store.get_shared(scope, opened.entity_id)
    ticket = sessions.issue_launch(scope, opened.launch_context(shared_view_id=opened.entity_id))
    metadata = file_card_metadata(
        viewer_origin, source.file_id, target.view.name if target.view else checked.file.filename
    )
    await _present_shared_card(opened, metadata, ticket=ticket, bot_client=bot_client, viewer_origin=viewer_origin)


async def _present_shared_card(
    opened: WorkObjectOpen,
    metadata: dict[str, Any],
    *,
    ticket: str,
    bot_client: AsyncWebClient,
    viewer_origin: str,
) -> None:
    """Present shared card metadata after the caller checks access and issues the ticket."""
    entity = metadata["entities"][0]
    entity["url"] = opened.entity_url
    entity["external_ref"] = {"id": opened.entity_id, "type": opened.entity_type}
    entity["entity_payload"]["attributes"]["full_size_preview"]["preview_url"] = embed_preview_url(
        viewer_origin, ticket
    )
    await bot_client.api_call("entity.presentDetails", json={"trigger_id": opened.trigger_id, "metadata": entity})
