"""Keep share reservations and confirmations durable across cancellation."""

import asyncio
from pathlib import Path
from unittest.mock import AsyncMock

import pytest

from rowside.domain.saved_view import SavedSource, SavedView, SavedViewDefinition, SaveViewRequest, ShareViewRequest
from rowside.domain.viewer_launch import SlackThread, ViewMessage, ViewPublication
from rowside.domain.viewer_scope import ViewerScope
from rowside.viewer_state.publishing import PublicationError, ViewPublisher, ViewSharing
from rowside.viewer_state.store import StateConflictError, ViewerStateStore

_SCOPE = ViewerScope(team_id="T1", user_id="U1", file_id="F1")
_THREAD = SlackThread(channel_id="C1", thread_ts="123.456")
_MESSAGE = ViewMessage(channel_id="C1", message_ts="123.789")


def test_cancelled_reservation_finishes_then_releases_an_unposted_share(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    async def exercise() -> None:
        store = ViewerStateStore(tmp_path)
        request = await _request(store)
        publisher = AsyncMock(spec=ViewPublisher)
        publisher.post.return_value = _MESSAGE
        sharing = ViewSharing(store, publisher)
        reserve = store.reserve_share
        entered, release = asyncio.Event(), asyncio.Event()

        async def reserve_paused(scope: ViewerScope, payload: ShareViewRequest, thread: SlackThread) -> ViewPublication:
            result = await reserve(scope, payload, thread)
            entered.set()
            await release.wait()
            return result

        monkeypatch.setattr(store, "reserve_share", reserve_paused)
        task = asyncio.create_task(sharing.share(_SCOPE, request, _THREAD))
        try:
            await asyncio.wait_for(entered.wait(), 2)
            task.cancel()
            await asyncio.sleep(0)
            task.cancel()
            await asyncio.sleep(0)
            assert not task.done()
            release.set()
            with pytest.raises(asyncio.CancelledError):
                await task
            publisher.post.assert_not_awaited()
            shared = await sharing.share(_SCOPE, request, _THREAD)
            assert shared.kind == "shared"
            publisher.post.assert_awaited_once()
        finally:
            release.set()
            await asyncio.gather(task, return_exceptions=True)
            await store.close()

    asyncio.run(exercise())


@pytest.mark.parametrize("uncertain", [False, True], ids=["definite-failure", "uncertain-failure"])
def test_cancellation_during_failure_recording_preserves_retry_classification(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, uncertain: bool
) -> None:
    async def exercise() -> None:
        store = ViewerStateStore(tmp_path)
        request = await _request(store)
        publisher = AsyncMock(spec=ViewPublisher)
        publisher.post.side_effect = [PublicationError("post failed", uncertain=uncertain), _MESSAGE]
        sharing = ViewSharing(store, publisher)
        fail = store.fail_share
        entered, release = asyncio.Event(), asyncio.Event()

        async def fail_paused(scope: ViewerScope, operation_id: str, *, uncertain: bool) -> None:
            entered.set()
            await release.wait()
            await fail(scope, operation_id, uncertain=uncertain)

        monkeypatch.setattr(store, "fail_share", fail_paused)
        task = asyncio.create_task(sharing.share(_SCOPE, request, _THREAD))
        try:
            await asyncio.wait_for(entered.wait(), 2)
            task.cancel()
            await asyncio.sleep(0)
            task.cancel()
            await asyncio.sleep(0)
            assert not task.done()
            release.set()
            with pytest.raises(asyncio.CancelledError):
                await task
            if uncertain:
                with pytest.raises(StateConflictError, match="may already"):
                    await sharing.share(_SCOPE, request, _THREAD)
                assert publisher.post.await_count == 1
            else:
                assert (await sharing.share(_SCOPE, request, _THREAD)).kind == "shared"
                assert publisher.post.await_count == 2
        finally:
            release.set()
            await asyncio.gather(task, return_exceptions=True)
            await store.close()

    asyncio.run(exercise())


def test_repeated_cancellation_waits_for_uncertain_post_bookkeeping(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    async def exercise() -> None:
        store = ViewerStateStore(tmp_path)
        request = await _request(store)
        publisher = AsyncMock(spec=ViewPublisher)
        posting, recording, release = asyncio.Event(), asyncio.Event(), asyncio.Event()
        recorders: list[asyncio.Task[object]] = []

        async def post(_view: SavedView, _thread: SlackThread, _operation_id: str) -> ViewMessage:
            posting.set()
            await asyncio.Event().wait()
            raise AssertionError("Post should be cancelled")

        fail = store.fail_share

        async def record(scope: ViewerScope, operation_id: str, *, uncertain: bool) -> None:
            current = asyncio.current_task()
            assert current is not None
            recorders.append(current)
            recording.set()
            await release.wait()
            await fail(scope, operation_id, uncertain=uncertain)

        publisher.post.side_effect = post
        monkeypatch.setattr(store, "fail_share", record)
        sharing = ViewSharing(store, publisher)
        task = asyncio.create_task(sharing.share(_SCOPE, request, _THREAD))
        try:
            await asyncio.wait_for(posting.wait(), 2)
            task.cancel()
            await asyncio.wait_for(recording.wait(), 2)
            task.cancel()
            await asyncio.sleep(0)
            assert not task.done()
            release.set()
            with pytest.raises(asyncio.CancelledError):
                await task
            with pytest.raises(StateConflictError, match="may already"):
                await sharing.share(_SCOPE, request, _THREAD)
            publisher.post.assert_awaited_once()
        finally:
            release.set()
            await asyncio.gather(task, *recorders, return_exceptions=True)
            await store.close()

    asyncio.run(exercise())


def test_cancelled_confirmation_still_records_the_known_message(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    async def exercise() -> None:
        store = ViewerStateStore(tmp_path)
        request = await _request(store)
        publisher = AsyncMock(spec=ViewPublisher)
        publisher.post.return_value = _MESSAGE
        sharing = ViewSharing(store, publisher)
        finish = store.finish_share
        entered, release = asyncio.Event(), asyncio.Event()

        async def finish_paused(scope: ViewerScope, operation_id: str, message: ViewMessage) -> SavedView:
            entered.set()
            await release.wait()
            return await finish(scope, operation_id, message)

        monkeypatch.setattr(store, "finish_share", finish_paused)
        task = asyncio.create_task(sharing.share(_SCOPE, request, _THREAD))
        try:
            await asyncio.wait_for(entered.wait(), 2)
            task.cancel()
            await asyncio.sleep(0)
            assert not task.done()
            release.set()
            with pytest.raises(asyncio.CancelledError):
                await task
            shared = await sharing.share(_SCOPE, request, _THREAD)
            assert await store.shared_message(_SCOPE, shared.id) == _MESSAGE
            publisher.post.assert_awaited_once()
        finally:
            release.set()
            await asyncio.gather(task, return_exceptions=True)
            await store.close()

    asyncio.run(exercise())


def test_cancelled_duplicate_cannot_release_another_publication(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    async def exercise() -> None:
        store = ViewerStateStore(tmp_path)
        request = await _request(store)
        reserve = store.reserve_share
        await reserve(_SCOPE, request, _THREAD)
        publisher = AsyncMock(spec=ViewPublisher)
        sharing = ViewSharing(store, publisher)
        entered, release = asyncio.Event(), asyncio.Event()

        async def reserve_paused(scope: ViewerScope, payload: ShareViewRequest, thread: SlackThread) -> ViewPublication:
            entered.set()
            await release.wait()
            return await reserve(scope, payload, thread)

        monkeypatch.setattr(store, "reserve_share", reserve_paused)
        task = asyncio.create_task(sharing.share(_SCOPE, request, _THREAD))
        try:
            await asyncio.wait_for(entered.wait(), 2)
            task.cancel()
            release.set()
            outcome = (await asyncio.gather(task, return_exceptions=True))[0]
            assert isinstance(outcome, StateConflictError)
            with pytest.raises(StateConflictError, match="may already"):
                await reserve(_SCOPE, request, _THREAD)
            publisher.post.assert_not_awaited()
        finally:
            release.set()
            await asyncio.gather(task, return_exceptions=True)
            await store.close()

    asyncio.run(exercise())


async def _request(store: ViewerStateStore) -> ShareViewRequest:
    definition = SavedViewDefinition(source=SavedSource(file_id=_SCOPE.file_id), sql="SELECT 1")
    private = await store.save_view(_SCOPE, SaveViewRequest(name="Orders", definition=definition))
    return ShareViewRequest(private_view_id=private.id, expected_revision=1, name="Orders", operation_id="a" * 32)
