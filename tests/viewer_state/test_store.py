import asyncio
from pathlib import Path

import duckdb
import pytest

from rowside.domain.saved_view import (
    DeleteViewRequest,
    PreferenceUpdate,
    SavedSource,
    SavedViewDefinition,
    SaveViewRequest,
)
from rowside.domain.viewer_scope import ViewerScope
from rowside.viewer_state.store import StateConflictError, StateNotFoundError, ViewerStateStore


def test_definitions_and_preferences_survive_restart_and_keep_scopes_separate(tmp_path: Path) -> None:
    async def exercise() -> None:
        scope = ViewerScope(team_id="T1", user_id="U1", file_id="F1")
        store = ViewerStateStore(tmp_path)
        definition = SavedViewDefinition.model_validate(
            {
                "source": {"file_id": "F1", "workbook": {"sheet_id": "1", "table_name": "Orders"}},
                "sql": "SELECT * FROM data LIMIT 10",
                "grid": {
                    "sorts": [{"column": "status", "direction": "desc"}],
                    "filters": {"status": {"kind": "values", "values": ["open", None]}},
                },
                "columns": [{"column": "status", "data_type": "VARCHAR", "width": 150}],
                "result_view": "json",
            }
        )
        saved = await store.save_view(scope, SaveViewRequest(name="Open Orders", definition=definition))
        await store.save_preferences(scope, PreferenceUpdate(theme="light", expected_revision=0))
        await store.close()
        store = ViewerStateStore(tmp_path)
        try:
            restored = await store.load(scope)
            assert restored.views == (saved,)
            assert restored.views[0].definition == definition
            assert restored.preferences.theme == "light"
            assert restored.preferences.revision == 1
            for different in (
                scope.model_copy(update={"team_id": "T2"}),
                scope.model_copy(update={"user_id": "U2"}),
                scope.model_copy(update={"file_id": "F2"}),
            ):
                assert not (await store.load(different)).views
            assert (await store.load(scope.model_copy(update={"file_id": "F2"}))).preferences.theme == "light"
            assert (await store.load(scope.model_copy(update={"user_id": "U2"}))).preferences.revision == 0
        finally:
            await store.close()

    asyncio.run(exercise())


def test_competing_writes_detect_conflicts_and_hide_other_users_records(tmp_path: Path) -> None:
    async def exercise() -> None:
        scope = ViewerScope(team_id="T1", user_id="U1", file_id="F1")
        store = ViewerStateStore(tmp_path)
        definition = SavedViewDefinition(source=SavedSource(file_id="F1"), sql="SELECT 1")
        try:
            saved = await store.save_view(scope, SaveViewRequest(name="First", definition=definition))
            update = SaveViewRequest(name="Updated", definition=definition, view_id=saved.id, expected_revision=1)
            results = await asyncio.gather(
                store.save_view(scope, update), store.save_view(scope, update), return_exceptions=True
            )
            assert sum(isinstance(result, StateConflictError) for result in results) == 1
            assert (await store.load(scope)).views[0].revision == 2
            with pytest.raises(StateNotFoundError):
                await store.save_view(scope.model_copy(update={"user_id": "U2"}), update)
            await store.save_preferences(scope, PreferenceUpdate(theme="light", expected_revision=0))
            with pytest.raises(StateConflictError):
                await store.save_preferences(scope, PreferenceUpdate(theme="dark", expected_revision=0))
            with pytest.raises(ValueError, match="current file"):
                await store.save_view(
                    scope.model_copy(update={"file_id": "F2"}), SaveViewRequest(name="Wrong", definition=definition)
                )
        finally:
            await store.close()

    asyncio.run(exercise())


def test_deletion_checks_scope_and_revision_and_survives_restart(tmp_path: Path) -> None:
    async def exercise() -> None:
        scope = ViewerScope(team_id="T1", user_id="U1", file_id="F1")
        store = ViewerStateStore(tmp_path)
        definition = SavedViewDefinition(source=SavedSource(file_id="F1"), sql="SELECT 1")
        try:
            saved = await store.save_view(scope, SaveViewRequest(name="Delete Me", definition=definition))
            keep = await store.save_view(scope, SaveViewRequest(name="Keep Me", definition=definition))
            await store.save_preferences(scope, PreferenceUpdate(theme="light", expected_revision=0))
            updated = await store.save_view(
                scope, SaveViewRequest(name="Updated", definition=definition, view_id=saved.id, expected_revision=1)
            )
            for other in (
                scope.model_copy(update={"team_id": "T2"}),
                scope.model_copy(update={"user_id": "U2"}),
                scope.model_copy(update={"file_id": "F2"}),
            ):
                with pytest.raises(StateNotFoundError):
                    await store.delete_view(
                        other, DeleteViewRequest(view_id=saved.id, expected_revision=updated.revision)
                    )
            with pytest.raises(StateConflictError):
                await store.delete_view(scope, DeleteViewRequest(view_id=saved.id, expected_revision=1))
            assert len((await store.load(scope)).views) == 2
            assert (
                await store.delete_view(scope, DeleteViewRequest(view_id=saved.id, expected_revision=updated.revision))
                == saved.id
            )
            await store.close()
            store = ViewerStateStore(tmp_path)
            restored = await store.load(scope)
            assert restored.views == (keep,)
            assert restored.preferences.theme == "light"
            with pytest.raises(StateNotFoundError):
                await store.save_view(
                    scope,
                    SaveViewRequest(
                        name="Late Update", definition=definition, view_id=saved.id, expected_revision=updated.revision
                    ),
                )
        finally:
            await store.close()

    asyncio.run(exercise())


def test_future_schema_is_rejected_without_rewriting_it(tmp_path: Path) -> None:
    connection = duckdb.connect(str(tmp_path / "viewer.duckdb"))
    connection.execute("CREATE TABLE state_schema (version INTEGER)")
    connection.execute("INSERT INTO state_schema VALUES (99)")
    connection.close()
    store = ViewerStateStore(tmp_path)
    with pytest.raises(ValueError, match="schema version"):
        asyncio.run(store.load(ViewerScope(team_id="T1", user_id="U1", file_id="F1")))
    connection = duckdb.connect(str(tmp_path / "viewer.duckdb"))
    assert connection.execute("SELECT version FROM state_schema").fetchall() == [(99,)]
    connection.close()
