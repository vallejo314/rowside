"""Exercise database view persistence and scoped state routes."""

import asyncio
from pathlib import Path

import httpx2
import pytest
from fastapi import FastAPI, Header, HTTPException, Request
from pydantic import ValidationError

from rowside.auth.api import database_identity_from_authorization
from rowside.auth.viewer_sessions import ViewerSessions
from rowside.domain.db_resource import DatabaseResource, DatabaseResourceRegistry
from rowside.domain.saved_view import (
    DatabaseSavedSource,
    SavedSource,
    SavedViewDefinition,
    SaveViewRequest,
    ShareViewRequest,
)
from rowside.domain.viewer_launch import SlackThread, ViewerLaunchContext, ViewMessage
from rowside.domain.viewer_scope import DatabaseViewerScope, ViewerScope
from rowside.hosted.db_resource_api import create_database_resource_router
from rowside.viewer_state.api import create_state_router
from rowside.viewer_state.publishing import ViewSharing
from rowside.viewer_state.store import ViewerStateStore


class _Publisher:
    async def post(self, _view: object, _thread: SlackThread, _operation_id: str) -> ViewMessage:
        return ViewMessage(channel_id="C1", message_ts="123.789")

    async def rename(self, _view: object, _message: ViewMessage) -> None:
        pass


def test_legacy_file_definition_and_database_source_are_distinct() -> None:
    legacy = SavedViewDefinition.model_validate_json(
        '{"version":1,"source":{"file_id":"F1","workbook":null},"sql":"SELECT 1"}'
    )
    assert legacy.source == SavedSource(file_id="F1")
    definition = SavedViewDefinition(
        version=2, source=DatabaseSavedSource(resource_id="demo-analytics"), sql="SELECT 1"
    )
    assert "password" not in definition.model_dump_json()
    with pytest.raises(ValidationError):
        SavedViewDefinition(version=1, source=DatabaseSavedSource(resource_id="demo-analytics"), sql="SELECT 1")
    with pytest.raises(ValidationError, match="Version-two database views"):
        SavedViewDefinition(
            version=2, source=DatabaseSavedSource(resource_id="demo-analytics", engine="starrocks"), sql="SELECT 1"
        )
    with pytest.raises(ValidationError, match="explicit engine"):
        SavedViewDefinition(version=3, source=DatabaseSavedSource(resource_id="demo-analytics"), sql="SELECT 1")


def test_same_resource_id_cannot_reinterpret_postgres_view_as_starrocks(tmp_path: Path) -> None:
    asyncio.run(_check_engine_scopes(tmp_path))


async def _check_engine_scopes(tmp_path: Path) -> None:
    store = ViewerStateStore(tmp_path)
    postgres = ViewerScope(team_id="T123", user_id="U123", file_id="db:warehouse")
    starrocks = ViewerScope(team_id="T123", user_id="U123", file_id="db:starrocks:warehouse")
    pg_definition = SavedViewDefinition(version=2, source=DatabaseSavedSource(resource_id="warehouse"), sql="SELECT 1")
    sr_definition = SavedViewDefinition(
        version=3, source=DatabaseSavedSource(resource_id="warehouse", engine="starrocks"), sql="SELECT 1"
    )
    try:
        saved = await store.save_view(postgres, SaveViewRequest(name="Old query", definition=pg_definition))
        assert (await store.load(starrocks)).views == ()
        with pytest.raises(ValueError, match="current database resource"):
            await store.save_view(starrocks, SaveViewRequest(name="Wrong engine", definition=pg_definition))
        with pytest.raises(ValueError, match="current database resource"):
            await store.save_view(postgres, SaveViewRequest(name="Wrong engine", definition=sr_definition))
        starrocks_saved = await store.save_view(
            starrocks, SaveViewRequest(name="StarRocks query", definition=sr_definition)
        )
        assert (await store.load(postgres)).views == (saved,)
        assert (await store.load(starrocks)).views == (starrocks_saved,)
    finally:
        await store.close()


def test_database_views_keep_revisions_and_authorization_scope(tmp_path: Path) -> None:
    asyncio.run(_exercise_database_views(tmp_path))


async def _exercise_database_views(tmp_path: Path) -> None:
    store = ViewerStateStore(tmp_path)
    sessions = ViewerSessions(b"s" * 32)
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
    definition = SavedViewDefinition(
        version=2,
        source=DatabaseSavedSource(resource_id=resource.id),
        sql="SELECT * FROM demo.orders",
    )
    owner = ViewerScope(team_id="T123", user_id="U123", file_id="db:demo-analytics")
    try:
        saved = await store.save_view(owner, SaveViewRequest(name="Orders", definition=definition))
        assert saved.revision == 1
        assert (await store.load(owner)).views == (saved,)
        with pytest.raises(ValueError, match="current database resource"):
            await store.save_view(
                owner.model_copy(update={"file_id": "db:other-data"}),
                SaveViewRequest(name="Wrong", definition=definition),
            )
        thread = SlackThread(channel_id="C1", thread_ts="123.456")
        shared = await ViewSharing(store, _Publisher()).share(
            owner,
            ShareViewRequest(
                private_view_id=saved.id, expected_revision=1, name="Shared Orders", operation_id="a" * 32
            ),
            thread,
        )
        recipient = owner.model_copy(update={"user_id": "U456"})
        assert (await store.get_shared(recipient, shared.id)).view == shared
        assert (await store.locate_shared_source("T123", shared.id)) == definition.source

        app = FastAPI()

        async def scope(resource_id: str, authorization: str | None = Header(default=None)) -> ViewerScope:
            identity = database_identity_from_authorization(authorization, sessions)
            try:
                registry.require(resource_id, identity.scope.team_id, identity.scope.user_id)
            except LookupError as error:
                raise HTTPException(status_code=404) from error
            return ViewerScope(
                team_id=identity.scope.team_id, user_id=identity.scope.user_id, file_id=f"db:{resource_id}"
            )

        def launch_context(request: Request) -> ViewerLaunchContext:
            return database_identity_from_authorization(request.headers.get("authorization"), sessions).launch

        app.include_router(create_database_resource_router(sessions, registry, prefix="", store=store))
        app.include_router(
            create_state_router(store, scope, prefix="/database/{resource_id}", launch_context_for=launch_context)
        )
        allowed = sessions.exchange(
            sessions.issue_launch(
                DatabaseViewerScope(team_id="T123", user_id="U456"),
                ViewerLaunchContext(thread=thread, shared_view_id=shared.id),
            )
        ).token
        denied = sessions.exchange(sessions.issue_launch(DatabaseViewerScope(team_id="T123", user_id="U999"))).token
        async with httpx2.AsyncClient(transport=httpx2.ASGITransport(app=app), base_url="http://test") as http:
            authorized = {"Authorization": f"Bearer {allowed}"}
            state = await http.get("/database/demo-analytics/state", headers=authorized)
            assert state.status_code == 200
            assert state.json()["initial_view"]["view"]["id"] == shared.id
            launch = await http.get("/database/launch", headers=authorized)
            assert launch.status_code == 200
            assert launch.json()["resource_id"] == resource.id
            hidden = await http.get("/database/demo-analytics/state", headers={"Authorization": f"Bearer {denied}"})
            assert hidden.status_code == 404
            missing = await http.get("/database/other-data/state", headers=authorized)
            assert missing.status_code == 404
            shared_path = f"/database/demo-analytics/shared-views/{shared.id}"
            assert (await http.get(shared_path, headers=authorized)).json()["view"]["id"] == shared.id
            assert (await http.get(shared_path, headers={"Authorization": f"Bearer {denied}"})).status_code == 404
            copied = await http.post(
                "/database/demo-analytics/shared-views/copy-private",
                headers=authorized,
                json={"shared_view_id": shared.id, "expected_revision": 1},
            )
            assert copied.status_code == 200
            assert copied.json()["kind"] == "private"
            updated_private = await http.post(
                "/database/demo-analytics/views",
                headers=authorized,
                json={
                    "view_id": copied.json()["id"],
                    "expected_revision": 1,
                    "name": "My Orders",
                    "definition": definition.model_dump(mode="json"),
                },
            )
            assert updated_private.status_code == 200
            assert updated_private.json()["revision"] == 2
            removed_private = await http.post(
                "/database/demo-analytics/views/delete",
                headers=authorized,
                json={"view_id": copied.json()["id"], "expected_revision": 2},
            )
            assert removed_private.status_code == 200
            updated_shared = await http.post(
                "/database/demo-analytics/shared-views/update",
                headers=authorized,
                json={
                    "view_id": shared.id,
                    "expected_revision": 1,
                    "name": "Shared Orders Updated",
                    "definition": definition.model_dump(mode="json"),
                },
            )
            assert updated_shared.status_code == 200
            assert updated_shared.json()["revision"] == 2
            deleted_shared = await http.post(
                "/database/demo-analytics/shared-views/delete",
                headers=authorized,
                json={"view_id": shared.id, "expected_revision": 2},
            )
            assert deleted_shared.status_code == 200
            assert (await http.get(shared_path, headers=authorized)).json() == {
                "source": definition.source.model_dump(mode="json"),
                "view": None,
            }
    finally:
        await store.close()
