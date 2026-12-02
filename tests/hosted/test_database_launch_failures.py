"""Contain saved-view storage failures at the database launch endpoint."""

import asyncio
from unittest.mock import AsyncMock, Mock

import httpx2
import pytest
from fastapi import FastAPI

from rowside.auth.viewer_sessions import ViewerSessions
from rowside.domain.db_resource import DatabaseResourceRegistry
from rowside.domain.saved_view import DatabaseSavedSource
from rowside.domain.viewer_launch import ViewerLaunchContext
from rowside.domain.viewer_scope import DatabaseViewerScope
from rowside.hosted.db_resource_api import create_database_resource_router
from rowside.viewer_state.store import StateDataError, StateStoreClosedError, ViewerStateStore
from tests.factories.db_resource import DatabaseResourceFactory


@pytest.mark.parametrize("stage", ["source", "definition"])
@pytest.mark.parametrize(("failure", "status"), [(StateDataError, 500), (StateStoreClosedError, 503)])
def test_database_launch_storage_errors_have_safe_statuses(stage: str, failure: type[Exception], status: int) -> None:
    async def exercise() -> None:
        store = Mock(spec=ViewerStateStore)
        store.locate_shared_source = AsyncMock(return_value=DatabaseSavedSource(resource_id="warehouse"))
        store.get_shared = AsyncMock()
        target = store.locate_shared_source if stage == "source" else store.get_shared
        target.side_effect = failure("stored-sentinel")
        sessions = ViewerSessions(b"s" * 32)
        token = sessions.exchange(
            sessions.issue_launch(
                DatabaseViewerScope(team_id="T123", user_id="U123"), ViewerLaunchContext(shared_view_id="a" * 32)
            )
        ).token
        registry = DatabaseResourceRegistry(
            resources=(DatabaseResourceFactory.build(id="warehouse", allowed_user_ids=frozenset({"U123"})),)
        )
        app = FastAPI()
        app.include_router(create_database_resource_router(sessions, registry, store=store))
        async with httpx2.AsyncClient(
            transport=httpx2.ASGITransport(app=app, raise_app_exceptions=False), base_url="http://test"
        ) as client:
            response = await client.get("/api/viewer/database/launch", headers={"Authorization": f"Bearer {token}"})
        assert response.status_code == status
        assert response.json()["detail"] == "Shared database view is unavailable"
        assert "stored-sentinel" not in response.text
        if stage == "source":
            store.get_shared.assert_not_awaited()

    asyncio.run(exercise())
