"""Keep saved definitions bound to the source selected by the server."""

import asyncio
import json
import traceback
from pathlib import Path
from unittest.mock import AsyncMock

import httpx2
import pytest
from fastapi import FastAPI

from rowside.domain.db_resource import DatabaseKind, database_scope_key
from rowside.domain.saved_view import (
    CopyToPrivateRequest,
    DatabaseSavedSource,
    SavedSource,
    SavedViewDefinition,
    SaveViewRequest,
    ShareViewRequest,
)
from rowside.domain.viewer_launch import SlackThread, ViewMessage
from rowside.domain.viewer_scope import ViewerScope
from rowside.domain.workbook import WorkbookSelection
from rowside.viewer_state.api import create_state_router
from rowside.viewer_state.publishing import ViewPublisher, ViewSharing
from rowside.viewer_state.store import StateDataError, ViewerStateStore


@pytest.mark.parametrize("engine", ["postgres", "starrocks"])
@pytest.mark.parametrize("operation", ["create-private", "update-private", "update-shared"])
def test_file_definition_cannot_replace_a_database_definition(
    tmp_path: Path, engine: DatabaseKind, operation: str
) -> None:
    async def exercise() -> None:
        store = ViewerStateStore(tmp_path)
        scope = ViewerScope(team_id="T1", user_id="U1", file_id=database_scope_key("warehouse", engine))
        definition = SavedViewDefinition(
            version=2 if engine == "postgres" else 3,
            source=DatabaseSavedSource(resource_id="warehouse", engine=engine),
            sql="SELECT 1",
        )
        try:
            private = await store.save_view(scope, SaveViewRequest(name="Private", definition=definition))
            request = ShareViewRequest(
                private_view_id=private.id, expected_revision=1, name="Shared", operation_id="a" * 32
            )
            await store.reserve_share(scope, request, SlackThread(channel_id="C1", thread_ts="123.456"))
            shared = await store.finish_share(
                scope, request.operation_id, ViewMessage(channel_id="C1", message_ts="123.789")
            )
            before = (await store.load(scope)).views
            app = FastAPI()
            app.include_router(create_state_router(store, lambda: scope))
            payload: dict[str, object] = {
                "name": "Forged",
                "definition": {"version": 1, "source": {"kind": "file", "file_id": scope.file_id}, "sql": "SELECT 2"},
            }
            path = "/views"
            if operation != "create-private":
                payload.update(view_id=shared.id if operation == "update-shared" else private.id, expected_revision=1)
            if operation == "update-shared":
                path = "/shared-views/update"
            async with httpx2.AsyncClient(transport=httpx2.ASGITransport(app=app), base_url="http://test") as client:
                response = await client.post(path, json=payload)
            assert response.status_code == 422
            assert (await store.load(scope)).views == before
            assert await store.locate_shared_source(scope.team_id, shared.id) == definition.source
        finally:
            await store.close()

    asyncio.run(exercise())


@pytest.mark.parametrize("corruption", ["file-namespace", "other-resource", "other-engine", "invalid-json"])
def test_inconsistent_private_definitions_fail_without_rewriting_records(tmp_path: Path, corruption: str) -> None:
    async def exercise() -> None:
        scope = ViewerScope(team_id="T1", user_id="U1", file_id="db:warehouse")
        store = ViewerStateStore(tmp_path)
        try:
            saved = await store.save_view(scope, SaveViewRequest(name="Orders", definition=_definition()))
            raw = _invalid_definition(corruption)
            assert store._connection is not None
            store._connection.execute("UPDATE saved_views SET definition = ? WHERE id = ?", [raw, saved.id])
            with pytest.raises(RuntimeError, match="invalid|inconsistent") as raised:
                await store.load(scope)
            assert "stored-sentinel" not in "".join(traceback.format_exception(raised.value))
            assert store._connection.execute(
                "SELECT definition FROM saved_views WHERE id = ?", [saved.id]
            ).fetchone() == (raw,)
            assert (await store.load(scope.model_copy(update={"user_id": "U2"}))).views == ()
        finally:
            await store.close()

    asyncio.run(exercise())


@pytest.mark.parametrize("corruption", ["definition", "source", "file-namespace"])
def test_inconsistent_shared_sources_cannot_be_read_or_copied(tmp_path: Path, corruption: str) -> None:
    async def exercise() -> None:
        scope = ViewerScope(team_id="T1", user_id="U1", file_id="db:warehouse")
        store = ViewerStateStore(tmp_path)
        try:
            private = await store.save_view(scope, SaveViewRequest(name="Private", definition=_definition()))
            request = ShareViewRequest(
                private_view_id=private.id, expected_revision=1, name="Shared", operation_id="a" * 32
            )
            await store.reserve_share(scope, request, SlackThread(channel_id="C1", thread_ts="123.456"))
            shared = await store.finish_share(
                scope, request.operation_id, ViewMessage(channel_id="C1", message_ts="123.789")
            )
            definition = (
                _invalid_definition("other-resource") if corruption == "definition" else _definition().model_dump_json()
            )
            source = (
                json.dumps({"kind": "file", "file_id": "db:stored-sentinel"})
                if corruption == "file-namespace"
                else DatabaseSavedSource(resource_id="stored-sentinel").model_dump_json()
                if corruption == "source"
                else _definition().source.model_dump_json()
            )
            assert store._connection is not None
            store._connection.execute(
                "UPDATE shared_views SET definition = ?, source = ? WHERE id = ?", [definition, source, shared.id]
            )
            if corruption != "definition":
                with pytest.raises(RuntimeError, match="invalid|inconsistent"):
                    await store.locate_shared_source(scope.team_id, shared.id)
            with pytest.raises(RuntimeError, match="invalid|inconsistent") as raised:
                await store.get_shared(scope, shared.id)
            assert "stored-sentinel" not in "".join(traceback.format_exception(raised.value))
            with pytest.raises(RuntimeError, match="invalid|inconsistent"):
                await store.load(scope)
            recipient = scope.model_copy(update={"user_id": "U2"})
            with pytest.raises(RuntimeError, match="invalid|inconsistent"):
                await store.copy_to_private(
                    recipient, CopyToPrivateRequest(shared_view_id=shared.id, expected_revision=1)
                )
            assert store._connection.execute("SELECT count(*) FROM saved_views WHERE user_id = 'U2'").fetchone() == (0,)
            assert store._connection.execute(
                "SELECT definition, source FROM shared_views WHERE id = ?", [shared.id]
            ).fetchone() == (definition, source)
        finally:
            await store.close()

    asyncio.run(exercise())


def test_invalid_private_definition_never_reaches_publication(tmp_path: Path) -> None:
    async def exercise() -> None:
        store = ViewerStateStore(tmp_path)
        scope = ViewerScope(team_id="T1", user_id="U1", file_id="db:warehouse")
        publisher = AsyncMock(spec=ViewPublisher)
        try:
            private = await store.save_view(scope, SaveViewRequest(name="Private", definition=_definition()))
            assert store._connection is not None
            store._connection.execute(
                "UPDATE saved_views SET definition = ? WHERE id = ?",
                [_invalid_definition("other-resource"), private.id],
            )
            request = ShareViewRequest(
                private_view_id=private.id, expected_revision=1, name="Shared", operation_id="a" * 32
            )
            with pytest.raises(RuntimeError, match="invalid|inconsistent"):
                await ViewSharing(store, publisher).share(
                    scope, request, SlackThread(channel_id="C1", thread_ts="123.456")
                )
            publisher.post.assert_not_awaited()
            assert store._connection.execute("SELECT count(*) FROM shared_views").fetchone() == (0,)
            assert store._connection.execute("SELECT count(*) FROM view_publications").fetchone() == (0,)
        finally:
            await store.close()

    asyncio.run(exercise())


def test_invalid_stored_definition_has_a_safe_server_error(tmp_path: Path) -> None:
    async def exercise() -> None:
        store = ViewerStateStore(tmp_path)
        scope = ViewerScope(team_id="T1", user_id="U1", file_id="db:warehouse")
        try:
            private = await store.save_view(scope, SaveViewRequest(name="Private", definition=_definition()))
            request = ShareViewRequest(
                private_view_id=private.id, expected_revision=1, name="Shared", operation_id="a" * 32
            )
            await store.reserve_share(scope, request, SlackThread(channel_id="C1", thread_ts="123.456"))
            shared = await store.finish_share(
                scope, request.operation_id, ViewMessage(channel_id="C1", message_ts="123.789")
            )
            invalid = _definition().model_dump(mode="json")
            invalid["sql"] = {"private": "stored-sentinel"}
            assert store._connection is not None
            store._connection.execute(
                "UPDATE shared_views SET definition = ? WHERE id = ?", [json.dumps(invalid), shared.id]
            )
            app = FastAPI()
            app.include_router(create_state_router(store, lambda: scope))
            async with httpx2.AsyncClient(
                transport=httpx2.ASGITransport(app=app, raise_app_exceptions=False), base_url="http://test"
            ) as client:
                response = await client.get(f"/shared-views/{shared.id}")
            assert response.status_code == 500
            assert "stored-sentinel" not in response.text
        finally:
            await store.close()

    asyncio.run(exercise())


@pytest.mark.parametrize("kind", ["file", "postgres"])
def test_legacy_source_defaults_remain_readable_without_rewriting(tmp_path: Path, kind: str) -> None:
    async def exercise() -> None:
        definition = (
            SavedViewDefinition(
                source=SavedSource(file_id="F1", workbook=WorkbookSelection(sheet_id="1", table_name="Orders")),
                sql="SELECT 1",
            )
            if kind == "file"
            else _definition()
        )
        scope = ViewerScope(team_id="T1", user_id="U1", file_id="F1" if kind == "file" else "db:warehouse")
        store = ViewerStateStore(tmp_path)
        try:
            private = await store.save_view(scope, SaveViewRequest(name="Private", definition=definition))
            request = ShareViewRequest(
                private_view_id=private.id, expected_revision=1, name="Shared", operation_id="a" * 32
            )
            await store.reserve_share(scope, request, SlackThread(channel_id="C1", thread_ts="123.456"))
            shared = await store.finish_share(
                scope, request.operation_id, ViewMessage(channel_id="C1", message_ts="123.789")
            )
            payload = definition.model_dump(mode="json")
            payload["source"].pop("kind" if kind == "file" else "engine")
            legacy_definition, legacy_source = json.dumps(payload), json.dumps(payload["source"])
            assert store._connection is not None
            store._connection.execute(
                "UPDATE saved_views SET definition = ? WHERE id = ?", [legacy_definition, private.id]
            )
            store._connection.execute(
                "UPDATE shared_views SET definition = ?, source = ? WHERE id = ?",
                [legacy_definition, legacy_source, shared.id],
            )
            assert (await store.load(scope)).views == (private, shared)
            assert (await store.get_shared(scope, shared.id)).view == shared
            assert await store.locate_shared_source(scope.team_id, shared.id) == definition.source
            assert store._connection.execute(
                "SELECT definition, source FROM shared_views WHERE id = ?", [shared.id]
            ).fetchone() == (legacy_definition, legacy_source)
        finally:
            await store.close()

    asyncio.run(exercise())


def test_shared_workbook_reference_must_match_its_definition(tmp_path: Path) -> None:
    async def exercise() -> None:
        scope = ViewerScope(team_id="T1", user_id="U1", file_id="F1")
        store = ViewerStateStore(tmp_path)
        definition = SavedViewDefinition(
            source=SavedSource(file_id="F1", workbook=WorkbookSelection(sheet_id="1", table_name="Orders")),
            sql="SELECT 1",
        )
        try:
            private = await store.save_view(scope, SaveViewRequest(name="Private", definition=definition))
            request = ShareViewRequest(
                private_view_id=private.id, expected_revision=1, name="Shared", operation_id="a" * 32
            )
            await store.reserve_share(scope, request, SlackThread(channel_id="C1", thread_ts="123.456"))
            shared = await store.finish_share(
                scope, request.operation_id, ViewMessage(channel_id="C1", message_ts="123.789")
            )
            source = definition.source.model_dump(mode="json")
            source["workbook"]["sheet_id"] = "2"
            assert store._connection is not None
            store._connection.execute(
                "UPDATE shared_views SET source = ? WHERE id = ?", [json.dumps(source), shared.id]
            )
            with pytest.raises(RuntimeError, match="inconsistent"):
                await store.get_shared(scope, shared.id)
            with pytest.raises(RuntimeError, match="inconsistent"):
                await store.load(scope)
        finally:
            await store.close()

    asyncio.run(exercise())


@pytest.mark.parametrize("operation", ["retry", "confirm"])
def test_invalid_retained_publication_is_not_reactivated_or_published(tmp_path: Path, operation: str) -> None:
    async def exercise() -> None:
        scope = ViewerScope(team_id="T1", user_id="U1", file_id="db:warehouse")
        store = ViewerStateStore(tmp_path)
        publisher = AsyncMock(spec=ViewPublisher)
        publisher.post.return_value = ViewMessage(channel_id="C1", message_ts="123.789")
        try:
            private = await store.save_view(scope, SaveViewRequest(name="Private", definition=_definition()))
            request = ShareViewRequest(
                private_view_id=private.id, expected_revision=1, name="Shared", operation_id="a" * 32
            )
            thread = SlackThread(channel_id="C1", thread_ts="123.456")
            reserved = await store.reserve_share(scope, request, thread)
            if operation == "retry":
                await store.fail_share(scope, request.operation_id, uncertain=False)
            assert store._connection is not None
            raw = DatabaseSavedSource(resource_id="stored-sentinel").model_dump_json()
            store._connection.execute("UPDATE shared_views SET source = ? WHERE id = ?", [raw, reserved.view.id])
            before = store._connection.execute(
                "SELECT state, message, source FROM shared_views WHERE id = ?", [reserved.view.id]
            ).fetchone()
            status = store._connection.execute(
                "SELECT status FROM view_publications WHERE operation_id = ?", [request.operation_id]
            ).fetchone()
            with pytest.raises(StateDataError):
                if operation == "retry":
                    await ViewSharing(store, publisher).share(scope, request, thread)
                else:
                    await store.finish_share(scope, request.operation_id, publisher.post.return_value)
            publisher.post.assert_not_awaited()
            assert (
                store._connection.execute(
                    "SELECT state, message, source FROM shared_views WHERE id = ?", [reserved.view.id]
                ).fetchone()
                == before
            )
            assert (
                store._connection.execute(
                    "SELECT status FROM view_publications WHERE operation_id = ?", [request.operation_id]
                ).fetchone()
                == status
            )
            assert (await store.load(scope)).views == (private,)
        finally:
            await store.close()

    asyncio.run(exercise())


def _definition() -> SavedViewDefinition:
    return SavedViewDefinition(version=2, source=DatabaseSavedSource(resource_id="warehouse"), sql="SELECT 1")


def _invalid_definition(corruption: str) -> str:
    payload = _definition().model_dump(mode="json")
    if corruption == "file-namespace":
        payload.update(version=1, source={"kind": "file", "file_id": "db:stored-sentinel"})
    elif corruption == "other-resource":
        payload["source"]["resource_id"] = "stored-sentinel"
    elif corruption == "other-engine":
        payload.update(version=3, source={"kind": "database", "resource_id": "warehouse", "engine": "starrocks"})
    else:
        return "<stored-sentinel>"
    return json.dumps(payload)
