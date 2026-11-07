"""Check Docker removal races without contacting Docker."""

import asyncio
from unittest.mock import AsyncMock, Mock

import aiodocker
import pytest
from aiodocker.exceptions import DockerError

import rowside.worker.container.lifecycle as lifecycle
from rowside.worker.container.lifecycle import ContainerLifecycle
from rowside.worker.errors import WorkerProcessError

_REMOVING = "removal of container example is already in progress"


@pytest.mark.parametrize(
    "responses,removed",
    [
        ([None], True),
        ([DockerError(404, "not found")], False),
        ([DockerError(409, _REMOVING), DockerError(404, "not found")], True),
        ([DockerError(409, _REMOVING), None], True),
    ],
)
def test_removal_distinguishes_absence_from_completed_auto_removal(
    monkeypatch: pytest.MonkeyPatch, responses: list[Exception | None], removed: bool
) -> None:
    delete = AsyncMock(side_effect=responses)
    session, close = _session(monkeypatch, delete)
    assert asyncio.run(session._remove_container()) is removed
    assert delete.await_count == len(responses)
    close.assert_awaited_once()


def test_unrelated_docker_conflict_is_not_retried(monkeypatch: pytest.MonkeyPatch) -> None:
    conflict = DockerError(409, "container is running")
    delete = AsyncMock(side_effect=conflict)
    session, close = _session(monkeypatch, delete)
    with pytest.raises(WorkerProcessError, match="Could not remove") as raised:
        asyncio.run(session._remove_container())
    assert raised.value.__cause__ is conflict
    delete.assert_awaited_once_with(force=True)
    close.assert_awaited_once()


def test_persistent_auto_removal_conflict_has_one_bounded_deadline(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(lifecycle, "_DOCKER_CONTROL_TIMEOUT_SECONDS", 0.01)
    delete = AsyncMock(side_effect=DockerError(409, _REMOVING))
    session, close = _session(monkeypatch, delete)
    with pytest.raises(WorkerProcessError, match="Timed out removing") as raised:
        asyncio.run(session._remove_container())
    assert isinstance(raised.value.__cause__, TimeoutError)
    close.assert_awaited_once()


@pytest.mark.parametrize("already_removing", [False, True])
def test_removal_transport_failure_stays_visible(monkeypatch: pytest.MonkeyPatch, already_removing: bool) -> None:
    failure = OSError("synthetic Docker connection failure")
    responses: list[Exception] = ([DockerError(409, _REMOVING)] if already_removing else []) + [failure]
    session, close = _session(monkeypatch, AsyncMock(side_effect=responses))
    with pytest.raises(WorkerProcessError, match="Could not contact Docker") as raised:
        asyncio.run(session._remove_container())
    assert raised.value.__cause__ is failure
    close.assert_awaited_once()


def test_stalled_docker_delete_times_out_and_closes_the_client(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(lifecycle, "_DOCKER_CONTROL_TIMEOUT_SECONDS", 0.01)

    async def stalled_delete(*, force: bool) -> None:
        assert force
        await asyncio.Event().wait()

    session, close = _session(monkeypatch, AsyncMock(side_effect=stalled_delete))
    with pytest.raises(WorkerProcessError, match="Timed out removing"):
        asyncio.run(session._remove_container())
    close.assert_awaited_once()


def test_late_cleanup_retries_when_delete_and_control_client_close_both_fail(monkeypatch: pytest.MonkeyPatch) -> None:
    async def exercise() -> None:
        first, second = Mock(), Mock()
        first.containers.container.return_value.delete = AsyncMock(side_effect=DockerError(500, "delete failed"))
        first.close = AsyncMock(side_effect=OSError("control client close failed"))
        second.containers.container.return_value.delete = AsyncMock()
        second.close = AsyncMock()
        factory = Mock(side_effect=[first, second])
        monkeypatch.setattr(aiodocker, "Docker", factory)
        session = ContainerLifecycle("synthetic-worker", {})
        created = asyncio.create_task(asyncio.sleep(0, result=Mock()))

        await session._finish_late_create(created)

        assert factory.call_count == 2
        first.close.assert_awaited_once()
        second.containers.container.return_value.delete.assert_awaited_once_with(force=True)
        second.close.assert_awaited_once()

    asyncio.run(exercise())


def test_shutdown_drain_does_not_await_tasks_owned_by_another_event_loop() -> None:
    other_loop = asyncio.new_event_loop()
    other_task = other_loop.create_task(asyncio.sleep(0))
    lifecycle._BACKGROUND_CLEANUPS.add(other_task)
    try:
        asyncio.run(lifecycle.drain_background_cleanups())
        assert not other_task.done()
    finally:
        lifecycle._BACKGROUND_CLEANUPS.discard(other_task)
        other_task.cancel()
        other_loop.run_until_complete(asyncio.gather(other_task, return_exceptions=True))
        other_loop.close()


def _session(monkeypatch: pytest.MonkeyPatch, delete: AsyncMock) -> tuple[ContainerLifecycle, AsyncMock]:
    session = ContainerLifecycle("synthetic-worker", {})
    docker = Mock()
    docker.containers.container.return_value.delete = delete
    docker.close = AsyncMock()
    monkeypatch.setattr(aiodocker, "Docker", lambda: docker)
    return session, docker.close
