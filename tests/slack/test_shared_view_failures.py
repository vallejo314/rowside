"""Show a safe failure instead of launching inconsistent shared-view data."""

import asyncio
from unittest.mock import AsyncMock, Mock

import pytest
from slack_sdk.web.async_client import AsyncWebClient

from rowside.auth.viewer_sessions import ViewerSessions
from rowside.domain.db_resource import DatabaseResourceRegistry
from rowside.domain.saved_view import DatabaseSavedSource, SavedSource
from rowside.slack.shared_views import (
    DB_SHARED_VIEW_REF_TYPE,
    SHARED_VIEW_REF_TYPE,
    database_shared_view_url,
    shared_view_url,
)
from rowside.slack.work_object_handler import create_work_object_handler
from rowside.viewer_state.store import StateDataError, StateStoreClosedError, ViewerStateStore
from tests.factories.db_resource import DatabaseResourceFactory
from tests.factories.slack_file import SlackFileMetadataFactory
from tests.factories.work_object import WorkObjectOpenFactory


@pytest.mark.parametrize("kind", ["file", "database"])
@pytest.mark.parametrize("stage", ["source", "definition"])
@pytest.mark.parametrize("failure", [StateDataError, StateStoreClosedError])
def test_shared_view_storage_failure_never_presents_a_viewer(kind: str, stage: str, failure: type[Exception]) -> None:
    async def exercise() -> None:
        origin = "https://viewer.example.com"
        store = Mock(spec=ViewerStateStore)
        source = SavedSource(file_id="F123") if kind == "file" else DatabaseSavedSource(resource_id="warehouse")
        store.locate_shared_source = AsyncMock(return_value=source)
        store.get_shared = AsyncMock()
        target = store.locate_shared_source if stage == "source" else store.get_shared
        target.side_effect = failure("stored-sentinel")
        sessions = Mock(spec=ViewerSessions)
        bot = AsyncMock(spec=AsyncWebClient)
        user = AsyncMock(spec=AsyncWebClient)
        user.auth_test.return_value = {"team_id": "T123", "user_id": "U123"}
        user.files_info.return_value = {"file": SlackFileMetadataFactory.build(id="F123")}
        registry = DatabaseResourceRegistry(
            resources=(DatabaseResourceFactory.build(id="warehouse", allowed_user_ids=frozenset({"U123"})),)
        )
        handler = create_work_object_handler(
            user_token_for=AsyncMock(return_value="xoxp-test"),
            auth_url_for=AsyncMock(),
            bot_client=bot,
            sessions=sessions,
            viewer_origin=origin,
            user_client_factory=lambda _token: user,
            state_store=store,
            db_resources=registry,
        )
        view_id = "a" * 32
        opened = WorkObjectOpenFactory.build(
            entity_id=view_id,
            entity_type=SHARED_VIEW_REF_TYPE if kind == "file" else DB_SHARED_VIEW_REF_TYPE,
            entity_url=shared_view_url(origin, "F123", view_id)
            if kind == "file"
            else database_shared_view_url(origin, "warehouse", view_id),
        )
        await handler(opened)
        bot.api_call.assert_awaited_once_with(
            "entity.presentDetails", json={"trigger_id": opened.trigger_id, "error": {"status": "internal_error"}}
        )
        sessions.issue_launch.assert_not_called()

    asyncio.run(exercise())
