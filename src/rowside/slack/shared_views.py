"""Render shared-view cards and open them after the recipient's source access is checked."""

import asyncio
from typing import Any
from urllib.parse import quote

from slack_sdk.errors import SlackApiError
from slack_sdk.web.async_client import AsyncWebClient

from rowside.auth.viewer_sessions import ViewerSessions
from rowside.domain.db_resource import DatabaseResourceRegistry, database_scope_key
from rowside.domain.saved_view import DatabaseSavedSource, SavedSource, SavedView
from rowside.domain.viewer_launch import SlackThread, ViewerLaunchContext, ViewMessage
from rowside.domain.viewer_scope import DatabaseViewerScope, ViewerScope
from rowside.domain.work_object_open import WorkObjectOpen
from rowside.slack.db_reader_card import database_reader_card_metadata
from rowside.slack.file_access import authorize_viewer_file
from rowside.slack.responses import error_code, response_data
from rowside.slack.work_object_details import (
    InvalidFileCard,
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
    """Use the app's bot to maintain its shared-view replies."""

    def __init__(self, client: AsyncWebClient, viewer_origin: str) -> None:
        """Use a client configured without automatic posting retries."""
        self._client = client
        self._origin = viewer_origin

    async def post(self, view: SavedView, thread: SlackThread, operation_id: str) -> ViewMessage:
        """Post one reserved view and classify whether Slack may have accepted it."""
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
        """Refresh the original reply while preserving its entity reference."""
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
    """Give a shared record a stable URL independent of its name or revision."""
    return f"{file_entity_url(viewer_origin, file_id)}/views/{quote(view_id, safe='')}"


def database_shared_view_url(viewer_origin: str, resource_id: str, view_id: str) -> str:
    """Give a shared database definition a stable Item URL."""
    reader = database_reader_entity_url(viewer_origin)
    return f"{reader}/resources/{quote(resource_id, safe='')}/views/{quote(view_id, safe='')}"


def shared_card_metadata(viewer_origin: str, view: SavedView) -> dict[str, Any]:
    """Render the name and public reference without SQL or viewer credentials."""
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
    """Match the shared reference and canonical URL to its stored source."""
    if opened.entity_type != SHARED_VIEW_REF_TYPE or opened.entity_url != shared_view_url(
        viewer_origin, file_id, opened.entity_id
    ):
        raise InvalidFileCard("Work Object does not match this shared view")


def require_database_shared_card(opened: WorkObjectOpen, viewer_origin: str, resource_id: str) -> None:
    """Match a database Item reference to its stored source."""
    if opened.entity_type != DB_SHARED_VIEW_REF_TYPE or opened.entity_url != database_shared_view_url(
        viewer_origin, resource_id, opened.entity_id
    ):
        raise InvalidFileCard("Work Object does not match this shared database view")


async def present_database_shared_details(
    opened: WorkObjectOpen,
    *,
    store: ViewerStateStore,
    resources: DatabaseResourceRegistry,
    bot_client: AsyncWebClient,
    sessions: ViewerSessions,
    viewer_origin: str,
) -> None:
    """Check current source access before launching a shared database view."""
    source = await store.locate_shared_source(opened.team_id, opened.entity_id)
    if not isinstance(source, DatabaseSavedSource):
        raise InvalidFileCard("Shared view has a different source kind")
    require_database_shared_card(opened, viewer_origin, source.resource_id)
    resource = resources.require(source.resource_id, opened.team_id, opened.user_id)
    if resource.kind != source.engine:
        raise InvalidFileCard("Shared view belongs to a different database engine")
    scope = ViewerScope(
        team_id=opened.team_id,
        user_id=opened.user_id,
        file_id=database_scope_key(resource.id, resource.kind),
    )
    target = await store.get_shared(scope, opened.entity_id)
    thread = (
        SlackThread(channel_id=opened.channel_id, thread_ts=opened.thread_ts or opened.message_ts)
        if opened.channel_id and opened.message_ts
        else None
    )
    ticket = sessions.issue_launch(
        DatabaseViewerScope(team_id=opened.team_id, user_id=opened.user_id),
        ViewerLaunchContext(thread=thread, shared_view_id=opened.entity_id),
    )
    metadata = (
        shared_card_metadata(viewer_origin, target.view)
        if target.view
        else database_reader_card_metadata(viewer_origin)
    )
    entity = metadata["entities"][0]
    entity["url"] = opened.entity_url
    entity["external_ref"] = {"id": opened.entity_id, "type": DB_SHARED_VIEW_REF_TYPE}
    entity["entity_payload"]["attributes"]["full_size_preview"]["preview_url"] = embed_preview_url(
        viewer_origin, ticket
    )
    await bot_client.api_call("entity.presentDetails", json={"trigger_id": opened.trigger_id, "metadata": entity})


async def present_shared_details(
    opened: WorkObjectOpen,
    *,
    store: ViewerStateStore,
    user_client: AsyncWebClient,
    bot_client: AsyncWebClient,
    sessions: ViewerSessions,
    viewer_origin: str,
) -> None:
    """Authorize the source before issuing a shared-view or deletion-fallback launch."""
    source = await store.locate_shared_source(opened.team_id, opened.entity_id)
    if not isinstance(source, SavedSource):
        raise InvalidFileCard("Shared view has a different source kind")
    require_shared_card(opened, viewer_origin, source.file_id)
    scope = ViewerScope(team_id=opened.team_id, user_id=opened.user_id, file_id=source.file_id)
    checked = await authorize_viewer_file(scope, user_client)
    target = await store.get_shared(scope, opened.entity_id)
    thread = (
        SlackThread(channel_id=opened.channel_id, thread_ts=opened.thread_ts or opened.message_ts)
        if opened.channel_id and opened.message_ts
        else None
    )
    ticket = sessions.issue_launch(scope, ViewerLaunchContext(thread=thread, shared_view_id=opened.entity_id))
    metadata = file_card_metadata(
        viewer_origin, source.file_id, target.view.name if target.view else checked.file.filename
    )
    entity = metadata["entities"][0]
    entity["url"] = opened.entity_url
    entity["external_ref"] = {"id": opened.entity_id, "type": SHARED_VIEW_REF_TYPE}
    entity["entity_payload"]["attributes"]["full_size_preview"]["preview_url"] = embed_preview_url(
        viewer_origin, ticket
    )
    await bot_client.api_call("entity.presentDetails", json={"trigger_id": opened.trigger_id, "metadata": entity})
