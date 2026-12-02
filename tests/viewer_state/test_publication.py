import asyncio
from pathlib import Path
from typing import cast
from unittest.mock import AsyncMock

import pytest

from rowside.domain.saved_view import (
    SavedSource,
    SavedView,
    SavedViewDefinition,
    SaveViewRequest,
    ShareViewRequest,
    UpdateSharedViewRequest,
)
from rowside.domain.viewer_launch import SlackThread, ViewMessage
from rowside.domain.viewer_scope import ViewerScope
from rowside.viewer_state.publishing import PublicationError, ViewPublisher, ViewSharing
from rowside.viewer_state.store import StateConflictError, ViewerStateStore


def test_shared_reply_updates_finish_with_the_latest_name(tmp_path: Path) -> None:
    async def exercise() -> None:
        store = ViewerStateStore(tmp_path)
        scope = ViewerScope(team_id="T1", user_id="U1", file_id="F1")
        definition = SavedViewDefinition(source=SavedSource(file_id="F1"), sql="SELECT 1")
        began, release = asyncio.Event(), asyncio.Event()
        visible = {"name": "Original"}

        async def rename(view: SavedView, _message: ViewMessage) -> None:
            if view.name == "Two":
                began.set()
                await release.wait()
            visible["name"] = view.name

        publisher = AsyncMock()
        publisher.post.return_value = ViewMessage(channel_id="C1", message_ts="123.789")
        publisher.rename.side_effect = rename
        sharing = ViewSharing(store, cast(ViewPublisher, publisher))
        try:
            private = await store.save_view(scope, SaveViewRequest(name="Original", definition=definition))
            shared = await sharing.share(
                scope,
                ShareViewRequest(
                    private_view_id=private.id, expected_revision=1, name="Original", operation_id="a" * 32
                ),
                SlackThread(channel_id="C1", thread_ts="123.456"),
            )
            first = asyncio.create_task(
                sharing.update(
                    scope,
                    UpdateSharedViewRequest(view_id=shared.id, expected_revision=1, name="Two", definition=definition),
                )
            )
            await asyncio.wait_for(began.wait(), 2)
            second = asyncio.create_task(
                sharing.update(
                    scope,
                    UpdateSharedViewRequest(
                        view_id=shared.id, expected_revision=2, name="Three", definition=definition
                    ),
                )
            )

            async def wait_for_commit() -> None:
                while True:
                    current = (await store.get_shared(scope, shared.id)).view
                    if current is not None and current.revision == 3:
                        return
                    await asyncio.sleep(0)

            await asyncio.wait_for(wait_for_commit(), 2)
            release.set()
            await asyncio.gather(first, second)
            assert visible["name"] == "Three"
            assert len(sharing._reply_updates) == 0
        finally:
            release.set()
            await store.close()

    asyncio.run(exercise())


def test_definite_post_failure_can_retry_and_reply_failure_reports_saved_definition(tmp_path: Path) -> None:
    async def exercise() -> None:
        store = ViewerStateStore(tmp_path)
        scope = ViewerScope(team_id="T1", user_id="U1", file_id="F1")
        definition = SavedViewDefinition(source=SavedSource(file_id="F1"), sql="SELECT 1")
        publisher = AsyncMock()
        publisher.post.side_effect = [
            PublicationError("Cannot reply", uncertain=False),
            ViewMessage(channel_id="C1", message_ts="123.789"),
        ]
        sharing = ViewSharing(store, cast(ViewPublisher, publisher))
        try:
            private = await store.save_view(scope, SaveViewRequest(name="Original", definition=definition))
            request = ShareViewRequest(
                private_view_id=private.id, expected_revision=1, name="Original", operation_id="a" * 32
            )
            thread = SlackThread(channel_id="C1", thread_ts="123.456")
            with pytest.raises(PublicationError):
                await sharing.share(scope, request, thread)
            shared = await sharing.share(scope, request, thread)
            publisher.rename.side_effect = TimeoutError()
            updated = await sharing.update(
                scope,
                UpdateSharedViewRequest(view_id=shared.id, expected_revision=1, name="Renamed", definition=definition),
            )
            assert updated.reply_warning and "View saved" in updated.reply_warning
            assert (await store.get_shared(scope, shared.id)).view.name == "Renamed"  # type: ignore[union-attr]
            publisher.post.assert_awaited_with(publisher.post.call_args.args[0], thread, request.operation_id)
            assert publisher.post.await_count == 2
        finally:
            await store.close()

    asyncio.run(exercise())


def test_confirmed_share_without_a_message_reference_is_not_reposted(tmp_path: Path) -> None:
    async def exercise() -> None:
        store = ViewerStateStore(tmp_path)
        scope = ViewerScope(team_id="T1", user_id="U1", file_id="F1")
        publisher = AsyncMock(spec=ViewPublisher)
        publisher.post.return_value = ViewMessage(channel_id="C1", message_ts="123.789")
        sharing = ViewSharing(store, publisher)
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
            thread = SlackThread(channel_id="C1", thread_ts="123.456")
            shared = await sharing.share(scope, request, thread)
            assert store._connection is not None
            store._connection.execute("UPDATE shared_views SET message = NULL WHERE id = ?", [shared.id])
            with pytest.raises(StateConflictError):
                await sharing.share(scope, request, thread)
            publisher.post.assert_awaited_once()
        finally:
            await store.close()

    asyncio.run(exercise())
