"""Check Docker removal races without contacting Docker."""

import asyncio
from pathlib import Path
from unittest.mock import AsyncMock, Mock

import aiodocker
import pytest
from aiodocker.exceptions import DockerError

import slack_parquet_viewer.worker.container.runner as runner
from slack_parquet_viewer.worker.container.runner import ContainerWorkerSession
from slack_parquet_viewer.worker.errors import WorkerProcessError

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
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, responses: list[Exception | None], removed: bool
) -> None:
    delete = AsyncMock(side_effect=responses)
    session, close = _session(tmp_path, monkeypatch, delete)
    assert asyncio.run(session._remove_container()) is removed
    assert delete.await_count == len(responses)
    close.assert_awaited_once()


def test_unrelated_docker_conflict_is_not_retried(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    conflict = DockerError(409, "container is running")
    delete = AsyncMock(side_effect=conflict)
    session, close = _session(tmp_path, monkeypatch, delete)
    with pytest.raises(WorkerProcessError, match="Could not remove") as raised:
        asyncio.run(session._remove_container())
    assert raised.value.__cause__ is conflict
    delete.assert_awaited_once_with(force=True)
    close.assert_awaited_once()


def test_persistent_auto_removal_conflict_has_one_bounded_deadline(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(runner, "_DOCKER_CONTROL_TIMEOUT_SECONDS", 0.01)
    delete = AsyncMock(side_effect=DockerError(409, _REMOVING))
    session, close = _session(tmp_path, monkeypatch, delete)
    with pytest.raises(WorkerProcessError, match="Timed out removing") as raised:
        asyncio.run(session._remove_container())
    assert isinstance(raised.value.__cause__, TimeoutError)
    close.assert_awaited_once()


@pytest.mark.parametrize("already_removing", [False, True])
def test_removal_transport_failure_stays_visible(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, already_removing: bool
) -> None:
    failure = OSError("synthetic Docker connection failure")
    responses: list[Exception] = ([DockerError(409, _REMOVING)] if already_removing else []) + [failure]
    session, close = _session(tmp_path, monkeypatch, AsyncMock(side_effect=responses))
    with pytest.raises(WorkerProcessError, match="Could not contact Docker") as raised:
        asyncio.run(session._remove_container())
    assert raised.value.__cause__ is failure
    close.assert_awaited_once()


def test_stalled_docker_delete_times_out_and_closes_the_client(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(runner, "_DOCKER_CONTROL_TIMEOUT_SECONDS", 0.01)

    async def stalled_delete(*, force: bool) -> None:
        assert force
        await asyncio.Event().wait()

    session, close = _session(tmp_path, monkeypatch, AsyncMock(side_effect=stalled_delete))
    with pytest.raises(WorkerProcessError, match="Timed out removing"):
        asyncio.run(session._remove_container())
    close.assert_awaited_once()


def _session(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, delete: AsyncMock
) -> tuple[ContainerWorkerSession, AsyncMock]:
    source = tmp_path / "source"
    source.write_bytes(b"synthetic")
    session = ContainerWorkerSession(source, image="synthetic:unused")
    docker = Mock()
    docker.containers.container.return_value.delete = delete
    docker.close = AsyncMock()
    monkeypatch.setattr(aiodocker, "Docker", lambda: docker)
    return session, docker.close
