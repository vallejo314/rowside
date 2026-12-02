import asyncio
from pathlib import Path

import pytest

from rowside.domain.saved_view import (
    CopyToPrivateRequest,
    DeleteViewRequest,
    PreferenceUpdate,
    SavedSource,
    SavedView,
    SavedViewDefinition,
    SaveViewRequest,
    ShareViewRequest,
)
from rowside.domain.viewer_launch import SlackThread, ViewMessage
from rowside.domain.viewer_scope import ViewerScope
from rowside.viewer_state import store as state_store
from rowside.viewer_state.store import StateCapacityError, StateConflictError, ViewerStateStore

SCOPE = ViewerScope(team_id="T1", user_id="U1", file_id="F1")
THREAD = SlackThread(channel_id="C1", thread_ts="123.456")
MESSAGE = ViewMessage(channel_id="C1", message_ts="123.789")
DEFINITION = SavedViewDefinition(source=SavedSource(file_id="F1"), sql="SELECT 1")


def test_private_quota_serializes_creates_and_permits_replacement_at_capacity(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(state_store, "MAX_SAVED_VIEWS", 2)

    async def exercise() -> None:
        store = ViewerStateStore(tmp_path)
        try:
            original = await store.save_view(SCOPE, SaveViewRequest(name="Straße", definition=DEFINITION))
            results = await asyncio.gather(
                *(store.save_view(SCOPE, SaveViewRequest(name=name, definition=DEFINITION)) for name in ("A", "B")),
                return_exceptions=True,
            )
            assert sum(isinstance(result, SavedView) for result in results) == 1
            assert sum(isinstance(result, StateCapacityError) for result in results) == 1
            with pytest.raises(StateConflictError):
                await store.save_view(SCOPE, SaveViewRequest(name=" STRASSE ", definition=DEFINITION))
            updated = await store.save_view(
                SCOPE, SaveViewRequest(name="STRASSE", definition=DEFINITION, view_id=original.id, expected_revision=1)
            )
            assert updated.id == original.id and updated.revision == 2
            request = ShareViewRequest(
                private_view_id=updated.id, expected_revision=2, name="straße", operation_id="a" * 32
            )
            await store.reserve_share(SCOPE, request, THREAD)
            shared = await store.finish_share(SCOPE, request.operation_id, MESSAGE)
            copied = await store.copy_to_private(
                SCOPE, CopyToPrivateRequest(shared_view_id=shared.id, expected_revision=1)
            )
            assert copied.id == original.id and copied.revision == 3
            other = SCOPE.model_copy(update={"user_id": "U2"})
            assert (await store.save_view(other, SaveViewRequest(name="Straße", definition=DEFINITION))).revision == 1
            assert len([view for view in (await store.load(SCOPE)).views if view.kind == "private"]) == 2
        finally:
            await store.close()

    asyncio.run(exercise())


def test_preferences_detect_competing_writes_from_different_files(tmp_path: Path) -> None:
    async def exercise() -> None:
        store = ViewerStateStore(tmp_path)
        try:
            other_file = SCOPE.model_copy(update={"file_id": "F2"})
            results = await asyncio.gather(
                store.save_preferences(SCOPE, PreferenceUpdate(theme="light", expected_revision=0)),
                store.save_preferences(other_file, PreferenceUpdate(theme="dark", expected_revision=0)),
                return_exceptions=True,
            )
            assert sum(isinstance(result, StateConflictError) for result in results) == 1
            first, second = (await store.load(SCOPE)).preferences, (await store.load(other_file)).preferences
            assert first == second and first.revision == 1
        finally:
            await store.close()

    asyncio.run(exercise())


def test_shared_quotas_count_uncertainty_and_retained_records_but_allow_failed_retry(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(state_store, "MAX_SHARED_VIEWS", 2)
    monkeypatch.setattr(state_store, "MAX_SHARED_RECORDS", 3)
    monkeypatch.setattr(state_store, "MAX_PENDING_PUBLICATIONS", 1)

    async def exercise() -> None:
        store = ViewerStateStore(tmp_path)
        try:
            private = await store.save_view(SCOPE, SaveViewRequest(name="Private", definition=DEFINITION))
            requests = [
                ShareViewRequest(
                    private_view_id=private.id,
                    expected_revision=1,
                    name=f"Shared {index}",
                    operation_id=f"{index:032x}",
                )
                for index in range(4)
            ]
            first = await store.reserve_share(SCOPE, requests[0], THREAD)
            with pytest.raises(StateCapacityError, match="unresolved"):
                await store.reserve_share(SCOPE, requests[1], THREAD)
            await store.fail_share(SCOPE, requests[0].operation_id, uncertain=True)
            with pytest.raises(StateCapacityError, match="unresolved"):
                await store.reserve_share(SCOPE, requests[1], THREAD)
            await store.finish_share(SCOPE, requests[0].operation_id, MESSAGE)
            await store.reserve_share(SCOPE, requests[1], THREAD)
            await store.finish_share(SCOPE, requests[1].operation_id, MESSAGE)
            with pytest.raises(StateCapacityError, match="storage"):
                await store.reserve_share(SCOPE, requests[2], THREAD)
            await store.delete_shared(SCOPE, DeleteViewRequest(view_id=first.view.id, expected_revision=1))
            third = await store.reserve_share(SCOPE, requests[2], THREAD)
            await store.fail_share(SCOPE, requests[2].operation_id, uncertain=False)
            assert (await store.reserve_share(SCOPE, requests[2], THREAD)).view.id == third.view.id
            await store.fail_share(SCOPE, requests[2].operation_id, uncertain=False)
            with pytest.raises(StateCapacityError, match="storage"):
                await store.reserve_share(SCOPE, requests[3], THREAD)
            assert store._connection is not None
            assert store._connection.execute("SELECT count(*) FROM shared_views").fetchone() == (3,)
            assert store._connection.execute("SELECT count(*) FROM view_publications").fetchone() == (3,)
        finally:
            await store.close()

    asyncio.run(exercise())
