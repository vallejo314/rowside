"""Keep committed shared-view changes synchronized with their replies."""

import asyncio
from pathlib import Path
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
from rowside.viewer_state.publishing import ViewPublisher, ViewSharing
from rowside.viewer_state.store import ViewerStateStore

_SCOPE = ViewerScope(team_id="T1", user_id="U1", file_id="F1")


def test_cancelled_committed_update_still_refreshes_the_reply(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    async def exercise() -> None:
        store = ViewerStateStore(tmp_path)
        publisher = AsyncMock(spec=ViewPublisher)
        publisher.post.return_value = ViewMessage(channel_id="C1", message_ts="123.789")
        sharing = ViewSharing(store, publisher)
        shared = await _shared(store, sharing)
        committed, release = asyncio.Event(), asyncio.Event()
        update = store.update_shared

        async def paused(scope: ViewerScope, request: UpdateSharedViewRequest) -> SavedView:
            result = await update(scope, request)
            committed.set()
            await release.wait()
            return result

        monkeypatch.setattr(store, "update_shared", paused)
        task = asyncio.create_task(sharing.update(_SCOPE, _update(shared, 1, "Renamed")))
        try:
            await asyncio.wait_for(committed.wait(), 2)
            task.cancel()
            await asyncio.sleep(0)
            task.cancel()
            await asyncio.sleep(0)
            assert not task.done()
            release.set()
            with pytest.raises(asyncio.CancelledError):
                await task
            current = (await store.get_shared(_SCOPE, shared.id)).view
            assert current is not None and current.name == "Renamed"
            publisher.rename.assert_awaited_once_with(current, publisher.post.return_value)
        finally:
            release.set()
            await asyncio.gather(task, return_exceptions=True)
            await store.close()

    asyncio.run(exercise())


@pytest.mark.parametrize("fail_latest", [False, True], ids=["success", "failure-remains-retryable"])
def test_overlapping_updates_attempt_the_latest_reply_revision_once(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, fail_latest: bool
) -> None:
    async def exercise() -> None:
        store = ViewerStateStore(tmp_path)
        publisher = AsyncMock(spec=ViewPublisher)
        publisher.post.return_value = ViewMessage(channel_id="C1", message_ts="123.789")
        sharing = ViewSharing(store, publisher)
        shared = await _shared(store, sharing)
        began, release = asyncio.Event(), asyncio.Event()
        committed = {revision: asyncio.Event() for revision in (3, 4)}
        attempted: list[str] = []
        visible = [shared.name]
        failed = False
        update = store.update_shared

        async def observed_update(scope: ViewerScope, request: UpdateSharedViewRequest) -> SavedView:
            result = await update(scope, request)
            if result.revision in committed:
                committed[result.revision].set()
            return result

        async def rename(view: SavedView, _message: ViewMessage) -> None:
            nonlocal failed
            attempted.append(view.name)
            if view.name == "Two":
                began.set()
                await release.wait()
            if view.name == "Four" and fail_latest and not failed:
                failed = True
                raise TimeoutError("reply outcome unavailable")
            visible[0] = view.name

        monkeypatch.setattr(store, "update_shared", observed_update)
        publisher.rename.side_effect = rename
        tasks = [asyncio.create_task(sharing.update(_SCOPE, _update(shared, 1, "Two")))]
        try:
            await asyncio.wait_for(began.wait(), 2)
            tasks.append(asyncio.create_task(sharing.update(_SCOPE, _update(shared, 2, "Three"))))
            await asyncio.wait_for(committed[3].wait(), 2)
            tasks.append(asyncio.create_task(sharing.update(_SCOPE, _update(shared, 3, "Four"))))
            await asyncio.wait_for(committed[4].wait(), 2)
            release.set()
            results = await asyncio.gather(*tasks)
            if fail_latest:
                assert results[1].reply_warning and results[2].reply_warning is None
                assert attempted == ["Two", "Four", "Four"]
            else:
                assert attempted == ["Two", "Four"]
            assert visible[0] == "Four"
        finally:
            release.set()
            await asyncio.gather(*tasks, return_exceptions=True)
            await store.close()

    asyncio.run(exercise())


async def _shared(store: ViewerStateStore, sharing: ViewSharing) -> SavedView:
    private = await store.save_view(
        _SCOPE,
        SaveViewRequest(
            name="Original", definition=SavedViewDefinition(source=SavedSource(file_id="F1"), sql="SELECT 1")
        ),
    )
    return await sharing.share(
        _SCOPE,
        ShareViewRequest(private_view_id=private.id, expected_revision=1, name="Original", operation_id="a" * 32),
        SlackThread(channel_id="C1", thread_ts="123.456"),
    )


def _update(shared: SavedView, revision: int, name: str) -> UpdateSharedViewRequest:
    return UpdateSharedViewRequest(
        view_id=shared.id, expected_revision=revision, name=name, definition=shared.definition
    )
