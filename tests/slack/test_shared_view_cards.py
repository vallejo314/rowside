import asyncio
from pathlib import Path
from typing import cast
from unittest.mock import AsyncMock
from urllib.parse import parse_qs, urlsplit

import pytest
from slack_sdk.web.async_client import AsyncWebClient

from rowside.auth.viewer_sessions import ViewerSessions
from rowside.domain.db_resource import DatabaseResource, DatabaseResourceRegistry
from rowside.domain.saved_view import (
    DatabaseSavedSource,
    DeleteViewRequest,
    SavedSource,
    SavedView,
    SavedViewDefinition,
    SaveViewRequest,
    ShareViewRequest,
)
from rowside.domain.viewer_launch import SlackThread
from rowside.domain.viewer_scope import ViewerScope
from rowside.domain.work_object_open import WorkObjectOpen
from rowside.slack.file_access import SlackFileAccessDenied
from rowside.slack.shared_views import (
    DB_SHARED_VIEW_REF_TYPE,
    SHARED_VIEW_REF_TYPE,
    SlackViewPublisher,
    database_shared_view_url,
    present_database_shared_details,
    present_shared_details,
    shared_card_metadata,
    shared_view_url,
)
from rowside.slack.work_object_details import InvalidFileCard
from rowside.viewer_state.publishing import PublicationError, ViewSharing
from rowside.viewer_state.store import StateConflict, ViewerStateStore


def test_database_shared_item_rechecks_resource_access_and_canonical_url(tmp_path: Path) -> None:
    async def exercise() -> None:
        store = ViewerStateStore(tmp_path)
        sessions = ViewerSessions(b"s" * 32)
        owner = ViewerScope(team_id="T123", user_id="U123", file_id="db:demo-analytics")
        resource = DatabaseResource(
            id="demo-analytics",
            label="Demo Analytics",
            team_id="T123",
            allowed_user_ids=frozenset({"U123", "U456"}),
            host="db",
            port=5432,
            database="rowside_demo",
            username="reader",
            password_file=Path("unused"),
            docker_network="rowside-pg-demo_database",
            transport="isolated_local",
        )
        registry = DatabaseResourceRegistry(resources=(resource,))
        bot = AsyncMock()
        bot.chat_postMessage.return_value = {"channel": "C1", "ts": "123.789"}
        origin = "https://viewer.example.com"
        try:
            private = await store.save_view(
                owner,
                SaveViewRequest(
                    name="Orders",
                    definition=SavedViewDefinition(
                        version=2,
                        source=DatabaseSavedSource(resource_id=resource.id),
                        sql="SELECT * FROM demo.orders",
                    ),
                ),
            )
            shared = await ViewSharing(store, SlackViewPublisher(cast(AsyncWebClient, bot), origin)).share(
                owner,
                ShareViewRequest(private_view_id=private.id, expected_revision=1, name="Orders", operation_id="a" * 32),
                SlackThread(channel_id="C1", thread_ts="123.456"),
            )
            metadata = shared_card_metadata(origin, shared)
            assert metadata["entities"][0]["entity_type"] == "slack#/entities/item"
            assert metadata["entities"][0]["entity_payload"]["attributes"]["title"]["text"] == (
                "PostgreSQL Reader - Orders"
            )
            assert "SELECT" not in str(metadata)
            opened = WorkObjectOpen(
                team_id="T123",
                user_id="U456",
                entity_id=shared.id,
                entity_type=DB_SHARED_VIEW_REF_TYPE,
                entity_url=database_shared_view_url(origin, resource.id, shared.id),
                channel_id="C1",
                message_ts="123.789",
                thread_ts="123.456",
                trigger_id="trigger",
            )
            await present_database_shared_details(
                opened,
                store=store,
                resources=registry,
                bot_client=cast(AsyncWebClient, bot),
                sessions=sessions,
                viewer_origin=origin,
            )
            details = bot.api_call.call_args.kwargs["json"]["metadata"]
            assert details["entity_payload"]["attributes"]["title"]["text"] == "PostgreSQL Reader - Orders"
            ticket = parse_qs(
                urlsplit(details["entity_payload"]["attributes"]["full_size_preview"]["preview_url"]).query
            )["ticket"][0]
            identity = sessions.authenticate_identity(sessions.exchange(ticket).token)
            assert identity.scope.team_id == "T123" and identity.scope.user_id == "U456"
            assert identity.launch.shared_view_id == shared.id
            with pytest.raises(LookupError):
                await present_database_shared_details(
                    opened.model_copy(update={"user_id": "U999"}),
                    store=store,
                    resources=registry,
                    bot_client=cast(AsyncWebClient, bot),
                    sessions=sessions,
                    viewer_origin=origin,
                )
            with pytest.raises(InvalidFileCard):
                await present_database_shared_details(
                    opened.model_copy(update={"entity_url": origin + "/wrong"}),
                    store=store,
                    resources=registry,
                    bot_client=cast(AsyncWebClient, bot),
                    sessions=sessions,
                    viewer_origin=origin,
                )
            replacement = DatabaseResource(
                id=resource.id,
                label="Replacement",
                kind="starrocks",
                team_id="T123",
                allowed_user_ids=frozenset({"U456"}),
                host="starrocks",
                port=9030,
                database="rowside_demo",
                username="reader",
                password_file=Path("unused"),
                docker_network="rowside-starrocks-demo_database",
                transport="starrocks_demo",
            )
            with pytest.raises(InvalidFileCard, match="different database engine"):
                await present_database_shared_details(
                    opened,
                    store=store,
                    resources=DatabaseResourceRegistry(resources=(replacement,)),
                    bot_client=cast(AsyncWebClient, bot),
                    sessions=sessions,
                    viewer_origin=origin,
                )
            starrocks_view = shared.model_copy(
                update={
                    "definition": SavedViewDefinition(
                        version=3,
                        source=DatabaseSavedSource(resource_id=resource.id, engine="starrocks"),
                        sql="SELECT * FROM orders",
                    )
                }
            )
            assert (
                shared_card_metadata(origin, starrocks_view)["entities"][0]["entity_payload"]["attributes"]["title"][
                    "text"
                ]
                == "StarRocks Reader - Orders"
            )
        finally:
            await store.close()

    asyncio.run(exercise())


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
