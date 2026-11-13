"""Check database-session ownership during startup, reaping, and shutdown."""

import asyncio
from pathlib import Path
from typing import cast
from unittest.mock import AsyncMock, Mock

import pytest

import rowside.worker.db_supervisor as db_supervisor
from rowside.domain.db_resource import DatabaseResourceRegistry
from rowside.worker.db_container import DatabaseContainerSession
from rowside.worker.db_protocol import DatabaseWorkerRequest, DatabaseWorkerResponse
from rowside.worker.db_supervisor import DatabaseWorkerSupervisor
from rowside.worker.errors import WorkerProcessError
from tests.factories.db_resource import DatabaseResourceFactory


def test_failed_start_is_closed_before_the_unpublished_session_is_forgotten(tmp_path: Path) -> None:
    async def exercise() -> None:
        session = _session()
        session.start.side_effect = WorkerProcessError("startup failed")
        supervisor = _supervisor(tmp_path, {"first": session})
        with pytest.raises(WorkerProcessError, match="startup failed"):
            await supervisor.execute("first", _request())
        session.close.assert_awaited_once()
        await supervisor.close_all()
        session.close.assert_awaited_once()

    asyncio.run(exercise())


def test_cancelled_start_retains_ownership_until_cleanup_finishes(tmp_path: Path) -> None:
    async def exercise() -> None:
        session = _session()
        started = asyncio.Event()

        async def start() -> None:
            started.set()
            await asyncio.Event().wait()

        session.start.side_effect = start
        supervisor = _supervisor(tmp_path, {"first": session})
        executing = asyncio.create_task(supervisor.execute("first", _request()))
        await asyncio.wait_for(started.wait(), 1)
        executing.cancel()
        with pytest.raises(asyncio.CancelledError):
            await executing
        session.close.assert_awaited_once()
        await supervisor.close_all()
        session.close.assert_awaited_once()

    asyncio.run(exercise())


def test_failed_start_cleanup_remains_owned_for_retry(tmp_path: Path) -> None:
    async def exercise() -> None:
        session = _session()
        session.start.side_effect = WorkerProcessError("startup failed")
        session.close.side_effect = [WorkerProcessError("cleanup failed"), None]
        supervisor = _supervisor(tmp_path, {"first": session})
        with pytest.raises(WorkerProcessError, match="startup failed"):
            await supervisor.execute("first", _request())
        assert session.close.await_count == 1
        await supervisor.reap_idle()
        assert session.close.await_count == 2
        await supervisor.close_all()
        assert session.close.await_count == 2

    asyncio.run(exercise())


@pytest.mark.parametrize("operation", ["close_all", "reap_idle"])
def test_batch_cleanup_attempts_every_session_and_retains_only_failures(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, operation: str
) -> None:
    async def exercise() -> None:
        monkeypatch.setattr(db_supervisor, "monotonic", lambda: 1000)
        first, second = _session(), _session()
        first.close.side_effect = [WorkerProcessError("cleanup failed"), None]
        supervisor = _supervisor(tmp_path, {"first": first, "second": second})
        await supervisor.execute("first", _request())
        await supervisor.execute("second", _request())
        monkeypatch.setattr(db_supervisor, "monotonic", lambda: 1000 + db_supervisor.DATABASE_WORKER_IDLE_SECONDS + 1)
        cleanup = supervisor.close_all if operation == "close_all" else supervisor.reap_idle

        with pytest.raises(WorkerProcessError, match="cleanup failed"):
            await cleanup()
        first.close.assert_awaited_once()
        second.close.assert_awaited_once()
        await cleanup()
        assert first.close.await_count == 2
        second.close.assert_awaited_once()

    asyncio.run(exercise())


def test_completed_request_survives_concurrent_supervisor_shutdown(tmp_path: Path) -> None:
    async def exercise() -> None:
        session = _session()
        supervisor = _supervisor(tmp_path, {"first": session})
        response = DatabaseWorkerResponse(request_id="a" * 32, result={"ready": True})

        async def request(_request: DatabaseWorkerRequest) -> DatabaseWorkerResponse:
            await supervisor.close_all()
            return response

        session.request.side_effect = request
        assert await supervisor.execute("first", _request()) == response
        session.close.assert_awaited_once()

    asyncio.run(exercise())


def test_idle_reaping_preserves_active_sessions(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    async def exercise() -> None:
        monkeypatch.setattr(db_supervisor, "monotonic", lambda: 1000)
        session = _session()
        supervisor = _supervisor(tmp_path, {"first": session})
        await supervisor.execute("first", _request())
        session.active_count = 1
        monkeypatch.setattr(db_supervisor, "monotonic", lambda: 1000 + db_supervisor.DATABASE_WORKER_IDLE_SECONDS + 1)
        await supervisor.reap_idle()
        session.close.assert_not_awaited()
        session.active_count = 0
        await supervisor.reap_idle()
        session.close.assert_awaited_once()

    asyncio.run(exercise())


def test_cancelled_shutdown_finishes_all_sessions(tmp_path: Path) -> None:
    async def exercise() -> None:
        first, second = _session(), _session()
        supervisor = _supervisor(tmp_path, {"first": first, "second": second})
        await supervisor.execute("first", _request())
        await supervisor.execute("second", _request())
        entered, release = asyncio.Event(), asyncio.Event()

        async def close_first() -> None:
            entered.set()
            await release.wait()
            first.is_running = False

        first.close.side_effect = close_first
        closing = asyncio.create_task(supervisor.close_all())
        await asyncio.wait_for(entered.wait(), 1)
        closing.cancel()
        await asyncio.sleep(0)
        closing.cancel()
        release.set()
        with pytest.raises(asyncio.CancelledError):
            await closing
        second.close.assert_awaited_once()
        await supervisor.close_all()
        first.close.assert_awaited_once()
        second.close.assert_awaited_once()

    asyncio.run(exercise())


def test_concurrent_requests_share_one_startup(tmp_path: Path) -> None:
    async def exercise() -> None:
        session = _session()
        started, release = asyncio.Event(), asyncio.Event()

        async def start() -> None:
            started.set()
            await release.wait()
            session.is_running = True

        session.start.side_effect = start
        supervisor = _supervisor(tmp_path, {"first": session})
        first = asyncio.create_task(supervisor.execute("first", _request()))
        await asyncio.wait_for(started.wait(), 1)
        second = asyncio.create_task(supervisor.execute("first", _request()))
        release.set()
        await asyncio.gather(first, second)
        session.start.assert_awaited_once()
        assert session.request.await_count == 2
        await supervisor.close_all()

    asyncio.run(exercise())


def _session() -> Mock:
    session = Mock(is_running=False, active_count=0)

    async def start() -> None:
        session.is_running = True

    async def close() -> None:
        session.is_running = False

    session.start = AsyncMock(side_effect=start)
    session.close = AsyncMock(side_effect=close)
    session.request = AsyncMock(return_value=DatabaseWorkerResponse(request_id="a" * 32, result={}))
    return session


def _supervisor(root: Path, sessions: dict[str, Mock]) -> DatabaseWorkerSupervisor:
    registry = DatabaseResourceRegistry(resources=tuple(DatabaseResourceFactory.build(id=name) for name in sessions))
    return DatabaseWorkerSupervisor(
        registry,
        root=root,
        session_factory=lambda resource: cast(DatabaseContainerSession, sessions[resource.id]),
    )


def _request() -> DatabaseWorkerRequest:
    return DatabaseWorkerRequest(request_id="a" * 32, owner="viewer", viewer_key="T123:U123", operation="metadata")
