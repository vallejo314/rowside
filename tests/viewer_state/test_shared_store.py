import asyncio
from pathlib import Path

import duckdb
import pytest

from rowside.domain.saved_view import (
    CopyToPrivateRequest,
    DeleteViewRequest,
    SavedSource,
    SavedViewDefinition,
    SaveViewRequest,
    ShareViewRequest,
    UpdateSharedViewRequest,
)
from rowside.domain.viewer_launch import SlackThread, ViewMessage
from rowside.domain.viewer_scope import ViewerScope
from rowside.viewer_state.store import StateConflictError, StateDeletedError, StateNotFoundError, ViewerStateStore


def test_shared_changes_are_file_wide_and_private_copies_replace_only_the_current_owner(tmp_path: Path) -> None:
    async def exercise() -> None:
        first = ViewerScope(team_id="T1", user_id="U1", file_id="F1")
        second = first.model_copy(update={"user_id": "U2"})
        store = ViewerStateStore(tmp_path)
        definition = SavedViewDefinition(source=SavedSource(file_id="F1"), sql="SELECT 1")
        try:
            private = await store.save_view(first, SaveViewRequest(name="Orders", definition=definition))
            other_private = await store.save_view(second, SaveViewRequest(name=" ORDERS ", definition=definition))
            request = ShareViewRequest(
                private_view_id=private.id, expected_revision=1, name="Orders", operation_id="a" * 32
            )
            thread = SlackThread(channel_id="C1", thread_ts="123.456")
            reserved = await store.reserve_share(first, request, thread)
            assert not [view for view in (await store.load(second)).views if view.kind == "shared"]
            message = ViewMessage(channel_id="C1", message_ts="123.789")
            shared = await store.finish_share(first, request.operation_id, message)
            assert shared.id == reserved.view.id
            assert (await store.reserve_share(first, request, thread)).message == message
            changed = await store.update_shared(
                second,
                UpdateSharedViewRequest(
                    view_id=shared.id,
                    expected_revision=1,
                    name="Orders",
                    definition=definition.model_copy(update={"sql": "SELECT 2"}),
                ),
            )
            assert changed.revision == 2
            assert (await store.get_shared(first, shared.id)).view == changed
            copied = await store.copy_to_private(
                second, CopyToPrivateRequest(shared_view_id=shared.id, expected_revision=2)
            )
            assert copied.id == other_private.id
            assert copied.revision == 2
            assert copied.definition.sql == "SELECT 2"
            assert (await store.load(first)).views[0] == private
            for wrong in (first.model_copy(update={"team_id": "T2"}), first.model_copy(update={"file_id": "F2"})):
                assert not (await store.load(wrong)).views
                with pytest.raises(StateNotFoundError):
                    await store.get_shared(wrong, shared.id)
            await store.delete_shared(second, DeleteViewRequest(view_id=shared.id, expected_revision=2))
            assert (await store.get_shared(first, shared.id)).view is None
            assert (await store.get_shared(first, shared.id)).source == definition.source
            with pytest.raises(StateDeletedError):
                await store.copy_to_private(first, CopyToPrivateRequest(shared_view_id=shared.id, expected_revision=2))
            with pytest.raises(StateDeletedError):
                await store.update_shared(
                    first,
                    UpdateSharedViewRequest(
                        view_id=shared.id,
                        expected_revision=2,
                        name="Orders",
                        definition=definition,
                    ),
                )
            replacement = await store.reserve_share(
                first, request.model_copy(update={"operation_id": "b" * 32}), thread
            )
            assert replacement.view.id != shared.id
            await store.close()
            store = ViewerStateStore(tmp_path)
            assert (await store.get_shared(first, shared.id)).view is None
            assert (await store.locate_shared_source(first.team_id, shared.id)) == definition.source
        finally:
            await store.close()

    asyncio.run(exercise())


def test_publication_retries_and_restarts_do_not_claim_an_uncertain_post_twice(tmp_path: Path) -> None:
    async def exercise() -> None:
        scope = ViewerScope(team_id="T1", user_id="U1", file_id="F1")
        store = ViewerStateStore(tmp_path)
        definition = SavedViewDefinition(source=SavedSource(file_id="F1"), sql="SELECT 1")
        thread = SlackThread(channel_id="C1", thread_ts="123.456")
        try:
            private = await store.save_view(scope, SaveViewRequest(name="Private", definition=definition))
            request = ShareViewRequest(
                private_view_id=private.id, expected_revision=1, name="Shared", operation_id="a" * 32
            )
            original = await store.reserve_share(scope, request, thread)
            with pytest.raises(StateConflictError):
                await store.reserve_share(scope, request, thread)
            with pytest.raises(StateConflictError):
                await store.reserve_share(scope, request.model_copy(update={"operation_id": "b" * 32}), thread)
            await store.fail_share(scope, request.operation_id, uncertain=False)
            assert (await store.reserve_share(scope, request, thread)).view.id == original.view.id
            await store.close()
            store = ViewerStateStore(tmp_path)
            with pytest.raises(StateConflictError, match="may already"):
                await store.reserve_share(scope, request, thread)
            assert (await store.get_shared(scope, original.view.id)).view is not None
            await store.finish_share(scope, request.operation_id, ViewMessage(channel_id="C1", message_ts="123.789"))
            with pytest.raises(StateConflictError, match="different content"):
                await store.reserve_share(scope, request.model_copy(update={"name": "Different"}), thread)
        finally:
            await store.close()

    asyncio.run(exercise())


def test_v1_migration_preserves_definitions_and_avoids_existing_suffix_names(tmp_path: Path) -> None:
    definition = SavedViewDefinition(source=SavedSource(file_id="F1"), sql="SELECT 1")
    with duckdb.connect(str(tmp_path / "viewer.duckdb")) as connection:
        connection.execute("CREATE TABLE state_schema(version INTEGER)")
        connection.execute("INSERT INTO state_schema VALUES (1)")
        connection.execute(
            "CREATE TABLE saved_views(team_id VARCHAR, user_id VARCHAR, file_id VARCHAR, id VARCHAR, "
            "name VARCHAR, definition VARCHAR, revision INTEGER, PRIMARY KEY(team_id, user_id, file_id, id))"
        )
        for index, name in enumerate(["Orders", " ORDERS ", "Orders (2)"]):
            connection.execute(
                "INSERT INTO saved_views VALUES (?, ?, ?, ?, ?, ?, ?)",
                ["T1", "U1", "F1", f"{index:032x}", name, definition.model_dump_json(), index + 1],
            )

    async def exercise() -> None:
        store = ViewerStateStore(tmp_path)
        scope = ViewerScope(team_id="T1", user_id="U1", file_id="F1")
        try:
            views = (await store.load(scope)).views
            assert {view.id for view in views} == {f"{index:032x}" for index in range(3)}
            assert {view.name for view in views} == {"Orders", "ORDERS (3)", "Orders (2)"}
            assert all(view.definition == definition for view in views)
            await store.close()
            store = ViewerStateStore(tmp_path)
            assert (await store.load(scope)).views == views
            with pytest.raises(StateConflictError):
                await store.save_view(scope, SaveViewRequest(name="orders", definition=definition))
        finally:
            await store.close()

    asyncio.run(exercise())


def test_repeated_confirmation_cannot_repoint_an_existing_reply(tmp_path: Path) -> None:
    async def exercise() -> None:
        scope = ViewerScope(team_id="T1", user_id="U1", file_id="F1")
        store = ViewerStateStore(tmp_path)
        try:
            private = await store.save_view(
                scope,
                SaveViewRequest(
                    name="Orders", definition=SavedViewDefinition(source=SavedSource(file_id="F1"), sql="SELECT 1")
                ),
            )
            request = ShareViewRequest(
                private_view_id=private.id, expected_revision=1, name="Orders", operation_id="a" * 32
            )
            await store.reserve_share(scope, request, SlackThread(channel_id="C1", thread_ts="123.456"))
            original = ViewMessage(channel_id="C1", message_ts="123.789")
            shared = await store.finish_share(scope, request.operation_id, original)
            assert await store.finish_share(scope, request.operation_id, original) == shared
            with pytest.raises(StateConflictError):
                await store.finish_share(
                    scope, request.operation_id, ViewMessage(channel_id="C1", message_ts="999.123")
                )
            assert await store.shared_message(scope, shared.id) == original
        finally:
            await store.close()

    asyncio.run(exercise())
