"""Reject metadata requests after store shutdown without reopening the database."""

import asyncio
from pathlib import Path
from unittest.mock import AsyncMock

import duckdb
import httpx2
import pytest
from fastapi import FastAPI

from rowside.domain.viewer_launch import SlackThread, ViewerLaunchContext
from rowside.domain.viewer_scope import ViewerScope
from rowside.viewer_state.api import create_state_router
from rowside.viewer_state.publishing import ViewPublisher, ViewSharing
from rowside.viewer_state.store import ViewerStateStore

_VIEW_ID = "a" * 32
_DEFINITION = {"source": {"file_id": "F1"}, "sql": "SELECT 1"}


@pytest.mark.parametrize(
    ("method", "path", "payload"),
    [
        ("GET", "/state", None),
        ("GET", f"/shared-views/{_VIEW_ID}", None),
        ("POST", "/views", {"name": "Orders", "definition": _DEFINITION}),
        ("POST", "/views/delete", {"view_id": _VIEW_ID, "expected_revision": 1}),
        ("POST", "/preferences", {"theme": "light", "expected_revision": 0}),
        (
            "POST",
            "/views/share",
            {"private_view_id": _VIEW_ID, "expected_revision": 1, "name": "Orders", "operation_id": "b" * 32},
        ),
        (
            "POST",
            "/shared-views/update",
            {"view_id": _VIEW_ID, "expected_revision": 1, "name": "Orders", "definition": _DEFINITION},
        ),
        ("POST", "/shared-views/delete", {"view_id": _VIEW_ID, "expected_revision": 1}),
        ("POST", "/shared-views/copy-private", {"shared_view_id": _VIEW_ID, "expected_revision": 1}),
    ],
)
def test_closed_store_returns_unavailable_from_all_metadata_routes(
    tmp_path: Path, method: str, path: str, payload: dict[str, object] | None
) -> None:
    async def exercise() -> None:
        directory = tmp_path / "state"
        store = ViewerStateStore(directory)
        publisher = AsyncMock(spec=ViewPublisher)
        app = FastAPI()
        app.include_router(
            create_state_router(
                store,
                lambda: ViewerScope(team_id="T1", user_id="U1", file_id="F1"),
                sharing=ViewSharing(store, publisher),
                launch_context_for=lambda _request: ViewerLaunchContext(
                    thread=SlackThread(channel_id="C1", thread_ts="123.456")
                ),
            )
        )
        await store.close()
        try:
            async with httpx2.AsyncClient(transport=httpx2.ASGITransport(app=app), base_url="http://test") as client:
                response = await client.request(method, path, json=payload)
            assert response.status_code == 503
            assert not directory.exists()
            publisher.post.assert_not_awaited()
            publisher.rename.assert_not_awaited()
        finally:
            await store.close()

    asyncio.run(exercise())


def test_invalid_persisted_schema_is_still_a_server_error(tmp_path: Path) -> None:
    with duckdb.connect(str(tmp_path / "viewer.duckdb")) as connection:
        connection.execute("CREATE TABLE state_schema (version INTEGER)")
        connection.execute("INSERT INTO state_schema VALUES (99)")

    async def exercise() -> None:
        store = ViewerStateStore(tmp_path)
        app = FastAPI()
        app.include_router(create_state_router(store, lambda: ViewerScope(team_id="T1", user_id="U1", file_id="F1")))
        try:
            async with httpx2.AsyncClient(
                transport=httpx2.ASGITransport(app=app, raise_app_exceptions=False), base_url="http://test"
            ) as client:
                response = await client.get("/state")
            assert response.status_code == 500
        finally:
            await store.close()

    asyncio.run(exercise())
