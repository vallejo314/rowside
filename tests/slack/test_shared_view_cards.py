import asyncio
from pathlib import Path
from typing import cast
from unittest.mock import AsyncMock
from urllib.parse import parse_qs, urlsplit

import pytest
from slack_sdk.web.async_client import AsyncWebClient

from slack_parquet_viewer.auth.viewer_sessions import ViewerSessions
from slack_parquet_viewer.domain.saved_view import (
    DeleteViewRequest,
    SavedSource,
    SavedView,
    SavedViewDefinition,
    SaveViewRequest,
    ShareViewRequest,
)
from slack_parquet_viewer.domain.viewer_launch import SlackThread
from slack_parquet_viewer.domain.viewer_scope import ViewerScope
from slack_parquet_viewer.domain.work_object_open import WorkObjectOpen
from slack_parquet_viewer.slack.file_access import SlackFileAccessDenied
from slack_parquet_viewer.slack.shared_views import (
    SHARED_VIEW_REF_TYPE,
    SlackViewPublisher,
    present_shared_details,
    shared_card_metadata,
    shared_view_url,
)
from slack_parquet_viewer.viewer_state.publishing import PublicationError, ViewSharing
from slack_parquet_viewer.viewer_state.store import StateConflict, ViewerStateStore


def test_posts_and_updates_send_view_names_as_plain_text(monkeypatch: pytest.MonkeyPatch) -> None:
    async def exercise() -> None:
        client = AsyncWebClient(token="synthetic", retry_handlers=[])
        api_call = AsyncMock(return_value={"ok": True, "channel": "C1", "ts": "123.789"})
        monkeypatch.setattr(client, "api_call", api_call)
        publisher = SlackViewPublisher(client, "https://viewer.example.com")
        view = SavedView(
            id="a" * 32,
            kind="shared",
            name="Amount < 30 & <!here>",
            revision=1,
            definition=SavedViewDefinition(source=SavedSource(file_id="F1"), sql="SELECT 1"),
        )
        message = await publisher.post(view, SlackThread(channel_id="C1", thread_ts="123.456"), "b" * 32)
        await publisher.rename(view, message)
        assert [call.args[0] for call in api_call.await_args_list] == ["chat.postMessage", "chat.update"]
        for call in api_call.await_args_list:
            payload = call.kwargs["json"]
            assert payload["text"] == f"Open shared view: {view.name}"
            assert payload["mrkdwn"] is False
            assert payload["metadata"]["entities"][0]["entity_payload"]["attributes"]["title"]["text"] == view.name

    asyncio.run(exercise())


def test_shared_card_open_authorizes_the_recipient_and_retains_thread_and_deleted_source(tmp_path: Path) -> None:
    async def exercise() -> None:
        store = ViewerStateStore(tmp_path)
        creator = ViewerScope(team_id="T1", user_id="U1", file_id="F123")
        recipient = creator.model_copy(update={"user_id": "U2"})
        sessions = ViewerSessions(b"s" * 32)
        bot = AsyncMock()
        bot.chat_postMessage.return_value = {"channel": "C123", "ts": "123.789"}
        publisher = SlackViewPublisher(cast(AsyncWebClient, bot), "https://viewer.example.com")
        user = AsyncMock()
        user.auth_test.return_value = {"team_id": "T1", "user_id": "U2"}
        user.files_info.return_value = {
            "file": {
                "id": "F123",
                "name": "orders.parquet",
                "size": 1024,
                "is_external": False,
                "url_private_download": "https://files.slack.com/files-pri/T1-F123/download/orders.parquet",
                "file_access": "visible",
            }
        }
        try:
            private = await store.save_view(
                creator,
                SaveViewRequest(
                    name="Shared", definition=SavedViewDefinition(source=SavedSource(file_id="F123"), sql="SELECT 42")
                ),
            )
            shared = await ViewSharing(store, publisher).share(
                creator,
                ShareViewRequest(private_view_id=private.id, expected_revision=1, name="Shared", operation_id="a" * 32),
                SlackThread(channel_id="C123", thread_ts="123.456"),
            )
            metadata = shared_card_metadata("https://viewer.example.com", shared)
            assert "SELECT 42" not in str(metadata)
            assert "ticket" not in str(metadata)
            opened = WorkObjectOpen(
                team_id="T1",
                user_id="U2",
                entity_id=shared.id,
                entity_type=SHARED_VIEW_REF_TYPE,
                entity_url=shared_view_url("https://viewer.example.com", "F123", shared.id),
                channel_id="C123",
                message_ts="123.789",
                thread_ts="123.456",
                trigger_id="trigger",
            )
            await store.delete_shared(creator, DeleteViewRequest(view_id=shared.id, expected_revision=1))
            await present_shared_details(
                opened,
                store=store,
                user_client=cast(AsyncWebClient, user),
                bot_client=cast(AsyncWebClient, bot),
                sessions=sessions,
                viewer_origin="https://viewer.example.com",
            )
            user.files_info.assert_awaited_once_with(file="F123")
            details = bot.api_call.call_args.kwargs["json"]["metadata"]
            preview_url = details["entity_payload"]["attributes"]["full_size_preview"]["preview_url"]
            ticket = parse_qs(urlsplit(preview_url).query)["ticket"][0]
            identity = sessions.authenticate_identity(sessions.exchange(ticket).token)
            assert identity.scope == recipient
            assert identity.launch.shared_view_id == shared.id
            assert identity.launch.thread == SlackThread(channel_id="C123", thread_ts="123.456")
            user.auth_test.return_value = {"team_id": "T1", "user_id": "WRONG"}
            bot.api_call.reset_mock()
            with pytest.raises(SlackFileAccessDenied):
                await present_shared_details(
                    opened,
                    store=store,
                    user_client=cast(AsyncWebClient, user),
                    bot_client=cast(AsyncWebClient, bot),
                    sessions=sessions,
                    viewer_origin="https://viewer.example.com",
                )
            bot.api_call.assert_not_awaited()
        finally:
            await store.close()

    asyncio.run(exercise())


def test_lost_post_response_stays_uncertain_and_does_not_resend(tmp_path: Path) -> None:
    async def exercise() -> None:
        store = ViewerStateStore(tmp_path)
        scope = ViewerScope(team_id="T1", user_id="U1", file_id="F1")
        bot = AsyncMock()
        bot.chat_postMessage.side_effect = TimeoutError("private transport detail")
        publisher = ViewSharing(store, SlackViewPublisher(cast(AsyncWebClient, bot), "https://viewer.example.com"))
        try:
            private = await store.save_view(
                scope,
                SaveViewRequest(
                    name="Private", definition=SavedViewDefinition(source=SavedSource(file_id="F1"), sql="SELECT 1")
                ),
            )
            request = ShareViewRequest(
                private_view_id=private.id, expected_revision=1, name="Shared", operation_id="a" * 32
            )
            thread = SlackThread(channel_id="C1", thread_ts="123.456")
            with pytest.raises(PublicationError) as failure:
                await publisher.share(scope, request, thread)
            assert failure.value.uncertain
            assert "private transport detail" not in str(failure.value)
            with pytest.raises(StateConflict):
                await publisher.share(scope, request, thread)
            bot.chat_postMessage.assert_awaited_once()
            assert all(view.kind == "private" for view in (await store.load(scope)).views)
        finally:
            await store.close()

    asyncio.run(exercise())
