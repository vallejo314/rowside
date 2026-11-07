import asyncio
import json
import traceback
from pathlib import Path
from unittest.mock import AsyncMock

import httpx2
import pytest
from fastapi import FastAPI

from rowside.domain.saved_view import (
    CopyToPrivateRequest,
    PreferenceUpdate,
    SavedSource,
    SavedViewDefinition,
    SaveViewRequest,
    ShareViewRequest,
    UpdateSharedViewRequest,
)
from rowside.domain.viewer_launch import SlackThread, ViewMessage
from rowside.domain.viewer_scope import ViewerScope
from rowside.viewer_state.api import create_state_router
from rowside.viewer_state.publishing import ViewPublisher, ViewSharing
from rowside.viewer_state.store import StateDataError, ViewerStateStore

SCOPE = ViewerScope(team_id="T1", user_id="U1", file_id="F1")
THREAD = SlackThread(channel_id="C1", thread_ts="123.456")
MESSAGE = ViewMessage(channel_id="C1", message_ts="123.789")


@pytest.mark.parametrize("kind", ["private", "shared"])
@pytest.mark.parametrize(
    "column, value", [("id", "stored-sentinel"), ("name", "stored-sentinel" * 10), ("revision", 0)]
)
def test_invalid_view_metadata_has_a_safe_error_without_rewriting(
    tmp_path: Path, kind: str, column: str, value: str | int
) -> None:
    async def exercise() -> None:
        store = ViewerStateStore(tmp_path)
        try:
            request, shared_id = await _seed(store)
            table = "saved_views" if kind == "private" else "shared_views"
            view_id = request.private_view_id if kind == "private" else shared_id
            assert store._connection is not None
            store._connection.execute(f"UPDATE {table} SET {column} = ? WHERE id = ?", [value, view_id])
            before = store._connection.execute(f"SELECT * FROM {table}").fetchall()
            with pytest.raises(StateDataError) as raised:
                await store.load(SCOPE)
            assert "stored-sentinel" not in "".join(traceback.format_exception(raised.value))
            assert store._connection.execute(f"SELECT * FROM {table}").fetchall() == before
            if kind == "shared" and column != "id":
                app = FastAPI()
                app.include_router(create_state_router(store, lambda: SCOPE))
                async with httpx2.AsyncClient(
                    transport=httpx2.ASGITransport(app=app), base_url="http://test"
                ) as client:
                    response = await client.get(f"/shared-views/{shared_id}")
                assert response.status_code == 500
                assert response.json() == {"detail": "Saved view data could not be loaded"}
        finally:
            await store.close()

    asyncio.run(exercise())


@pytest.mark.parametrize("column, value", [("theme", "stored-sentinel"), ("revision", -1)])
def test_invalid_preferences_fail_safely_on_read_and_write(tmp_path: Path, column: str, value: str | int) -> None:
    async def exercise() -> None:
        store = ViewerStateStore(tmp_path)
        try:
            await store.save_preferences(SCOPE, PreferenceUpdate(theme="light", expected_revision=0))
            assert store._connection is not None
            store._connection.execute(f"UPDATE preferences SET {column} = ?", [value])
            before = store._connection.execute("SELECT * FROM preferences").fetchall()
            with pytest.raises(StateDataError) as raised:
                await store.load(SCOPE)
            assert "stored-sentinel" not in "".join(traceback.format_exception(raised.value))
            with pytest.raises(StateDataError):
                await store.save_preferences(SCOPE, PreferenceUpdate(theme="dark", expected_revision=1))
            assert store._connection.execute("SELECT * FROM preferences").fetchall() == before
            assert (await store.load(SCOPE.model_copy(update={"user_id": "U2"}))).preferences.revision == 0
        finally:
            await store.close()

    asyncio.run(exercise())


@pytest.mark.parametrize("raw", ["stored-sentinel", json.dumps({"channel_id": "C1", "message_ts": "stored-sentinel"})])
def test_invalid_message_blocks_replay_without_exposing_stored_data(tmp_path: Path, raw: str) -> None:
    async def exercise() -> None:
        store = ViewerStateStore(tmp_path)
        publisher = AsyncMock(spec=ViewPublisher)
        try:
            request, shared_id = await _seed(store)
            assert store._connection is not None
            store._connection.execute("UPDATE shared_views SET message = ? WHERE id = ?", [raw, shared_id])
            with pytest.raises(StateDataError) as raised:
                await ViewSharing(store, publisher).share(SCOPE, request, THREAD)
            assert "stored-sentinel" not in "".join(traceback.format_exception(raised.value))
            publisher.post.assert_not_awaited()
            assert store._connection.execute("SELECT message FROM shared_views").fetchone() == (raw,)
        finally:
            await store.close()

    asyncio.run(exercise())


def test_invalid_destination_cannot_confirm_or_expose_stored_data(tmp_path: Path) -> None:
    async def exercise() -> None:
        store = ViewerStateStore(tmp_path)
        try:
            request, _ = await _seed(store, published=False)
            assert store._connection is not None
            store._connection.execute("UPDATE view_publications SET destination = 'stored-sentinel'")
            with pytest.raises(StateDataError) as raised:
                await store.finish_share(SCOPE, request.operation_id, MESSAGE)
            assert "stored-sentinel" not in "".join(traceback.format_exception(raised.value))
            assert store._connection.execute("SELECT state, message FROM shared_views").fetchone() == ("pending", None)
            assert store._connection.execute("SELECT status FROM view_publications").fetchone() == ("posting",)
        finally:
            await store.close()

    asyncio.run(exercise())


@pytest.mark.parametrize("message", ["stored-sentinel", "", None])
def test_invalid_reply_reference_reports_the_successful_save_with_a_warning(
    tmp_path: Path, message: str | None
) -> None:
    async def exercise() -> None:
        store = ViewerStateStore(tmp_path)
        publisher = AsyncMock(spec=ViewPublisher)
        try:
            _, shared_id = await _seed(store)
            assert store._connection is not None
            store._connection.execute("UPDATE shared_views SET message = ?", [message])
            app = FastAPI()
            app.include_router(create_state_router(store, lambda: SCOPE, sharing=ViewSharing(store, publisher)))
            update = UpdateSharedViewRequest(
                view_id=shared_id,
                expected_revision=1,
                name="Changed",
                definition=SavedViewDefinition(source=SavedSource(file_id="F1"), sql="SELECT 2"),
            )
            async with httpx2.AsyncClient(transport=httpx2.ASGITransport(app=app), base_url="http://test") as client:
                response = await client.post("/shared-views/update", json=update.model_dump(mode="json"))
            assert response.status_code == 200
            assert response.json()["revision"] == 2
            assert response.json()["reply_warning"] == (
                "View saved, but its Slack reply could not be updated. Update again to retry."
            )
            assert "stored-sentinel" not in response.text
            current = (await store.get_shared(SCOPE, shared_id)).view
            assert current is not None and current.name == "Changed" and current.revision == 2
            publisher.rename.assert_not_awaited()
            assert store._connection.execute("SELECT message FROM shared_views").fetchone() == (message,)
        finally:
            await store.close()

    asyncio.run(exercise())


@pytest.mark.parametrize("column, value", [("id", "stored-sentinel"), ("revision", -1)])
def test_copy_rejects_invalid_private_destination_metadata_without_rewriting(
    tmp_path: Path, column: str, value: str | int
) -> None:
    async def exercise() -> None:
        store = ViewerStateStore(tmp_path)
        try:
            _, shared_id = await _seed(store)
            destination = await store.save_view(
                SCOPE,
                SaveViewRequest(
                    name="Shared", definition=SavedViewDefinition(source=SavedSource(file_id="F1"), sql="SELECT 2")
                ),
            )
            assert store._connection is not None
            store._connection.execute(f"UPDATE saved_views SET {column} = ? WHERE id = ?", [value, destination.id])
            before = store._connection.execute("SELECT * FROM saved_views ORDER BY id").fetchall()
            request = CopyToPrivateRequest(shared_view_id=shared_id, expected_revision=1)
            with pytest.raises(StateDataError) as raised:
                await store.copy_to_private(SCOPE, request)
            assert "stored-sentinel" not in "".join(traceback.format_exception(raised.value))
            app = FastAPI()
            app.include_router(create_state_router(store, lambda: SCOPE))
            async with httpx2.AsyncClient(transport=httpx2.ASGITransport(app=app), base_url="http://test") as client:
                response = await client.post("/shared-views/copy-private", json=request.model_dump(mode="json"))
            assert response.status_code == 500
            assert response.json() == {"detail": "Saved view data could not be loaded"}
            assert store._connection.execute("SELECT * FROM saved_views ORDER BY id").fetchall() == before
        finally:
            await store.close()

    asyncio.run(exercise())


@pytest.mark.parametrize("operation", ["read", "confirm", "retry"])
def test_unknown_shared_state_cannot_be_used_or_published(tmp_path: Path, operation: str) -> None:
    async def exercise() -> None:
        store = ViewerStateStore(tmp_path)
        try:
            request, shared_id = await _seed(store, published=False)
            assert store._connection is not None
            if operation == "retry":
                await store.fail_share(SCOPE, request.operation_id, uncertain=False)
                store._connection.execute("UPDATE view_publications SET status = 'stored-sentinel'")
            else:
                store._connection.execute("UPDATE shared_views SET state = 'stored-sentinel'")
            before = store._connection.execute("SELECT * FROM shared_views").fetchall()
            with pytest.raises(StateDataError):
                if operation == "read":
                    await store.get_shared(SCOPE, shared_id)
                elif operation == "confirm":
                    await store.finish_share(SCOPE, request.operation_id, MESSAGE)
                else:
                    await store.reserve_share(SCOPE, request, THREAD)
            assert store._connection.execute("SELECT * FROM shared_views").fetchall() == before
        finally:
            await store.close()

    asyncio.run(exercise())


async def _seed(store: ViewerStateStore, *, published: bool = True) -> tuple[ShareViewRequest, str]:
    private = await store.save_view(
        SCOPE,
        SaveViewRequest(
            name="Private", definition=SavedViewDefinition(source=SavedSource(file_id="F1"), sql="SELECT 1")
        ),
    )
    request = ShareViewRequest(private_view_id=private.id, expected_revision=1, name="Shared", operation_id="a" * 32)
    reserved = await store.reserve_share(SCOPE, request, THREAD)
    if published:
        await store.finish_share(SCOPE, request.operation_id, MESSAGE)
    return request, reserved.view.id
