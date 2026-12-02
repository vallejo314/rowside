"""Check scoped worker reuse, recovery, and independent admissions."""

import asyncio
from pathlib import Path
from typing import cast
from unittest.mock import AsyncMock, Mock

import pytest

from rowside.domain.query_errors import UnknownSqlSnapshotError
from rowside.domain.query_session import SnapshotRowRequest
from rowside.domain.schema import ResultSchema
from rowside.domain.source_reader import FileReader, ParquetReader
from rowside.domain.viewer_scope import ViewerScope
from rowside.hosted.file_source import PreparedSlackFile, SlackFilePreparer
from rowside.hosted.models import ViewerSourceInfo
from rowside.hosted.query_manager import (
    HostedQueryManager,
    HostedWorkerCapacityError,
    PrivateWorkerClient,
    _ScopedWorker,
)
from rowside.worker.errors import SupervisorOpenRejectedError, UnknownSupervisorSessionError, WorkerProcessError


class _Preparer:
    def __init__(self, root: Path) -> None:
        self.root = root
        self.calls = 0
        self.pause = False
        self.entered = asyncio.Event()
        self.resume = asyncio.Event()

    async def prepare(self, scope: ViewerScope) -> PreparedSlackFile:
        self.calls += 1
        if self.pause:
            self.entered.set()
            await self.resume.wait()
        directory = self.root / f"{self.calls:032x}"
        directory.mkdir()
        path = directory / "source"
        path.write_bytes(b"PAR1testPAR1")
        return PreparedSlackFile(scope=scope, filename="test.parquet", size_bytes=12, reader=ParquetReader(), path=path)


class _Supervisor:
    def __init__(self) -> None:
        self.opens = 0
        self.expire_next = False
        self.fail_close = False
        self.reject_open = False

    async def open(self, source_key: str, reader: FileReader) -> str:
        assert reader == ParquetReader()
        self.opens += 1
        if self.reject_open:
            raise SupervisorOpenRejectedError("capacity reached")
        return str(self.opens)

    async def fetch_schema(self, session_id: str) -> ResultSchema:
        if self.expire_next:
            self.expire_next = False
            raise UnknownSupervisorSessionError("expired")
        return ResultSchema(columns=())

    async def fetch_query_rows(self, session_id: str, request: SnapshotRowRequest) -> None:
        raise UnknownSqlSnapshotError("result evicted")

    async def close(self, session_id: str) -> None:
        if self.fail_close:
            raise RuntimeError("Docker unavailable")

    async def aclose(self) -> None:
        pass


def test_source_info_returns_only_public_metadata(tmp_path: Path) -> None:
    preparer = _Preparer(tmp_path)
    supervisor = _Supervisor()
    manager = HostedQueryManager(cast(SlackFilePreparer, preparer), cast(PrivateWorkerClient, supervisor))

    async def exercise() -> None:
        metadata = await manager.source_info(_scope("F1"))
        assert metadata == ViewerSourceInfo(filename="test.parquet", size_bytes=12, reader=ParquetReader())
        assert set(metadata.model_dump()) == {"filename", "size_bytes", "reader"}
        await manager.close_all()

    asyncio.run(exercise())


def test_expired_supervisor_session_is_replaced_on_next_request(tmp_path: Path) -> None:
    preparer = _Preparer(tmp_path)
    supervisor = _Supervisor()
    manager = HostedQueryManager(cast(SlackFilePreparer, preparer), cast(PrivateWorkerClient, supervisor))
    scope = _scope("F1")

    async def exercise() -> None:
        await manager.source_info(scope)
        supervisor.expire_next = True
        with pytest.raises(UnknownSupervisorSessionError):
            await manager.fetch_schema(scope)
        assert await manager.fetch_schema(scope) == ResultSchema(columns=())
        await manager.close_all()

    asyncio.run(exercise())

    assert preparer.calls == 2
    assert supervisor.opens == 2
    assert list(tmp_path.rglob("source")) == []


def test_slow_new_scope_does_not_block_an_existing_viewer(tmp_path: Path) -> None:
    preparer = _Preparer(tmp_path)
    supervisor = _Supervisor()
    manager = HostedQueryManager(cast(SlackFilePreparer, preparer), cast(PrivateWorkerClient, supervisor))

    async def exercise() -> None:
        await manager.fetch_schema(_scope("F1"))
        preparer.pause = True
        second = asyncio.create_task(manager.fetch_schema(_scope("F2")))
        await preparer.entered.wait()
        assert await asyncio.wait_for(manager.fetch_schema(_scope("F1")), 0.2) == ResultSchema(columns=())
        duplicate = asyncio.create_task(manager.fetch_schema(_scope("F2")))
        preparer.resume.set()
        await asyncio.gather(second, duplicate)
        await manager.close_all()

    asyncio.run(exercise())

    assert preparer.calls == 2
    assert supervisor.opens == 2


def test_missing_result_keeps_other_results_in_the_same_worker(tmp_path: Path) -> None:
    preparer = _Preparer(tmp_path)
    supervisor = _Supervisor()
    manager = HostedQueryManager(cast(SlackFilePreparer, preparer), cast(PrivateWorkerClient, supervisor))
    scope = _scope("F1")

    async def exercise() -> None:
        with pytest.raises(UnknownSqlSnapshotError):
            await manager.fetch_query_rows(scope, SnapshotRowRequest(result_id="0" * 32, start_row=0, end_row=1))
        assert await manager.fetch_schema(scope) == ResultSchema(columns=())
        await manager.close_all()

    asyncio.run(exercise())
    assert preparer.calls == 1
    assert supervisor.opens == 1


def test_cancelled_waiter_does_not_abandon_its_worker(tmp_path: Path) -> None:
    preparer = _Preparer(tmp_path)
    preparer.pause = True
    supervisor = _Supervisor()
    manager = HostedQueryManager(cast(SlackFilePreparer, preparer), cast(PrivateWorkerClient, supervisor))
    scope = _scope("F1")

    async def exercise() -> None:
        first = asyncio.create_task(manager.fetch_schema(scope))
        await preparer.entered.wait()
        first.cancel()
        with pytest.raises(asyncio.CancelledError):
            await first
        second = asyncio.create_task(manager.fetch_schema(scope))
        preparer.resume.set()
        assert await second == ResultSchema(columns=())
        await manager.close_all()

    asyncio.run(exercise())
    assert preparer.calls == 1
    assert supervisor.opens == 1
    assert list(tmp_path.rglob("source")) == []


def test_idle_scope_reopens_and_failed_release_keeps_ownership(tmp_path: Path) -> None:
    clock = [0.0]
    preparer = _Preparer(tmp_path)
    supervisor = _Supervisor()
    manager = HostedQueryManager(
        cast(SlackFilePreparer, preparer),
        cast(PrivateWorkerClient, supervisor),
        idle_seconds=10,
        clock=lambda: clock[0],
    )
    scope = _scope("F1")

    async def exercise() -> None:
        await manager.fetch_schema(scope)
        clock[0] = 11.0
        supervisor.fail_close = True
        with pytest.raises(RuntimeError, match="Docker unavailable"):
            await manager.fetch_schema(scope)
        supervisor.fail_close = False
        assert await manager.fetch_schema(scope) == ResultSchema(columns=())
        await manager.close_all()

    asyncio.run(exercise())
    assert preparer.calls == 2
    assert supervisor.opens == 2


def test_rejected_open_removes_its_unowned_file(tmp_path: Path) -> None:
    preparer = _Preparer(tmp_path)
    supervisor = _Supervisor()
    supervisor.reject_open = True
    manager = HostedQueryManager(cast(SlackFilePreparer, preparer), cast(PrivateWorkerClient, supervisor))

    async def exercise() -> None:
        with pytest.raises(SupervisorOpenRejectedError):
            await manager.fetch_schema(_scope("F1"))
        await manager.close_all()

    asyncio.run(exercise())
    assert list(tmp_path.rglob("source")) == []


@pytest.mark.parametrize("same_scope", [False, True], ids=["capacity-eviction", "same-scope"])
def test_active_request_keeps_its_worker_past_idle_expiry(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, same_scope: bool
) -> None:
    async def exercise() -> None:
        clock = [0.0]
        preparer, supervisor = _Preparer(tmp_path), _Supervisor()
        manager = HostedQueryManager(
            cast(SlackFilePreparer, preparer),
            cast(PrivateWorkerClient, supervisor),
            max_workers=1,
            idle_seconds=10,
            clock=lambda: clock[0],
        )
        entered, release = asyncio.Event(), asyncio.Event()

        async def fetch(session_id: str) -> ResultSchema:
            entered.set()
            await release.wait()
            return ResultSchema(columns=())

        monkeypatch.setattr(supervisor, "fetch_schema", fetch)
        closed = AsyncMock()
        monkeypatch.setattr(supervisor, "close", closed)
        request = asyncio.create_task(manager.fetch_schema(_scope("F1")))
        try:
            await asyncio.wait_for(entered.wait(), 1)
            clock[0] = 11
            if same_scope:
                await manager.source_info(_scope("F1"))
            else:
                with pytest.raises(HostedWorkerCapacityError):
                    await manager.source_info(_scope("F2"))
            closed.assert_not_awaited()
            release.set()
            await request
            clock[0] = 20
            await manager.source_info(_scope("F1"))
            assert supervisor.opens == 1
        finally:
            release.set()
            await asyncio.gather(request, return_exceptions=True)
            await manager.close_all()

    asyncio.run(exercise())


def test_shutdown_retains_failed_close_for_retry_before_closing_pool(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    async def exercise() -> None:
        preparer, supervisor = _Preparer(tmp_path), _Supervisor()
        manager = HostedQueryManager(cast(SlackFilePreparer, preparer), cast(PrivateWorkerClient, supervisor))
        closed: list[str] = []
        fail = True

        async def close(session_id: str) -> None:
            closed.append(session_id)
            if session_id == "1" and fail:
                raise WorkerProcessError("close failed")

        pool_close = AsyncMock()
        monkeypatch.setattr(supervisor, "close", close)
        monkeypatch.setattr(supervisor, "aclose", pool_close)
        await manager.source_info(_scope("F1"))
        await manager.source_info(_scope("F2"))
        with pytest.raises(WorkerProcessError, match="close failed"):
            await manager.close_all()
        assert sorted(closed) == ["1", "2"]
        pool_close.assert_not_awaited()
        assert len(list(tmp_path.rglob("source"))) == 1
        fail = False
        await manager.close_all()
        assert closed.count("1") == 2
        assert closed.count("2") == 1
        pool_close.assert_awaited_once()
        assert not list(tmp_path.rglob("source"))

    asyncio.run(exercise())


def test_cancelled_shutdown_finishes_pending_admission_and_cleanup(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    async def exercise() -> None:
        preparer, supervisor = _Preparer(tmp_path), _Supervisor()
        preparer.pause = True
        manager = HostedQueryManager(cast(SlackFilePreparer, preparer), cast(PrivateWorkerClient, supervisor))
        closed, pool_close = AsyncMock(), AsyncMock()
        monkeypatch.setattr(supervisor, "close", closed)
        monkeypatch.setattr(supervisor, "aclose", pool_close)
        opening = asyncio.create_task(manager.source_info(_scope("F1")))
        await asyncio.wait_for(preparer.entered.wait(), 1)
        closing = asyncio.create_task(manager.close_all())
        try:
            await asyncio.sleep(0)
            closing.cancel()
            await asyncio.sleep(0)
            closing.cancel()
            preparer.resume.set()
            with pytest.raises(asyncio.CancelledError):
                await closing
            with pytest.raises(WorkerProcessError, match="shutting down"):
                await opening
            closed.assert_awaited_once_with("1")
            pool_close.assert_awaited_once()
            assert not list(tmp_path.rglob("source"))
        finally:
            preparer.resume.set()
            await asyncio.gather(opening, closing, return_exceptions=True)
            await manager.close_all()

    asyncio.run(exercise())


def test_concurrent_shutdown_waiters_share_one_cleanup(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    async def exercise() -> None:
        preparer, supervisor = _Preparer(tmp_path), _Supervisor()
        manager = HostedQueryManager(cast(SlackFilePreparer, preparer), cast(PrivateWorkerClient, supervisor))
        await manager.source_info(_scope("F1"))
        entered, release = asyncio.Event(), asyncio.Event()

        async def close(_session_id: str) -> None:
            entered.set()
            await release.wait()

        pool_close = AsyncMock()
        monkeypatch.setattr(supervisor, "close", close)
        monkeypatch.setattr(supervisor, "aclose", pool_close)
        first = asyncio.create_task(manager.close_all())
        await asyncio.wait_for(entered.wait(), 1)
        second = asyncio.create_task(manager.close_all())
        try:
            await asyncio.sleep(0)
            assert not second.done()
            pool_close.assert_not_awaited()
            release.set()
            await asyncio.gather(first, second)
            await manager.close_all()
            pool_close.assert_awaited_once()
        finally:
            release.set()
            await asyncio.gather(first, second, return_exceptions=True)

    asyncio.run(exercise())


def test_shutdown_waits_for_active_request_before_releasing_source(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    async def exercise() -> None:
        preparer, supervisor = _Preparer(tmp_path), _Supervisor()
        manager = HostedQueryManager(cast(SlackFilePreparer, preparer), cast(PrivateWorkerClient, supervisor))
        entered, release, cleanup_entered = asyncio.Event(), asyncio.Event(), asyncio.Event()
        release_worker = manager._release

        async def release_started(session: _ScopedWorker) -> None:
            cleanup_entered.set()
            await release_worker(session)

        monkeypatch.setattr(manager, "_release", release_started)

        async def fetch(_session_id: str) -> ResultSchema:
            entered.set()
            await release.wait()
            assert list(tmp_path.rglob("source"))
            return ResultSchema(columns=())

        monkeypatch.setattr(supervisor, "fetch_schema", fetch)
        request = asyncio.create_task(manager.fetch_schema(_scope("F1")))
        await asyncio.wait_for(entered.wait(), 1)
        closing = asyncio.create_task(manager.close_all())
        try:
            await asyncio.wait_for(cleanup_entered.wait(), 1)
            assert not closing.done()
            assert list(tmp_path.rglob("source"))
            release.set()
            await asyncio.gather(request, closing)
        finally:
            release.set()
            await asyncio.gather(request, closing, return_exceptions=True)

    asyncio.run(exercise())


def test_failed_file_removal_keeps_cleanup_owned(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    async def exercise() -> None:
        preparer, supervisor = _Preparer(tmp_path), _Supervisor()
        manager = HostedQueryManager(cast(SlackFilePreparer, preparer), cast(PrivateWorkerClient, supervisor))
        await manager.source_info(_scope("F1"))
        original_remove = PreparedSlackFile.remove
        fail = True

        def remove(file: PreparedSlackFile) -> None:
            if fail:
                raise PermissionError("file locked")
            original_remove(file)

        monkeypatch.setattr(PreparedSlackFile, "remove", remove)
        with pytest.raises(PermissionError, match="file locked"):
            await manager.close_all()
        assert list(tmp_path.rglob("source"))
        fail = False
        await manager.close_all()
        assert not list(tmp_path.rglob("source"))

    asyncio.run(exercise())


def test_cancelled_owned_cleanup_remains_retryable(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    async def exercise() -> None:
        preparer, supervisor = _Preparer(tmp_path), _Supervisor()
        manager = HostedQueryManager(cast(SlackFilePreparer, preparer), cast(PrivateWorkerClient, supervisor))
        await manager.source_info(_scope("F1"))
        close = AsyncMock(side_effect=[asyncio.CancelledError(), None])
        pool_close = AsyncMock()
        monkeypatch.setattr(supervisor, "close", close)
        monkeypatch.setattr(supervisor, "aclose", pool_close)
        with pytest.raises(asyncio.CancelledError):
            await manager.close_all()
        pool_close.assert_not_awaited()
        assert list(tmp_path.rglob("source"))
        await manager.close_all()
        assert close.await_count == 2
        pool_close.assert_awaited_once()
        assert not list(tmp_path.rglob("source"))

    asyncio.run(exercise())


def test_failed_rejected_source_cleanup_preserves_open_rejection(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    async def exercise() -> None:
        preparer, supervisor = _Preparer(tmp_path), _Supervisor()
        rejection = SupervisorOpenRejectedError("worker capacity reached")
        monkeypatch.setattr(supervisor, "open", AsyncMock(side_effect=rejection))
        remove = Mock(side_effect=PermissionError("source locked"))
        monkeypatch.setattr(PreparedSlackFile, "remove", remove)
        manager = HostedQueryManager(cast(SlackFilePreparer, preparer), cast(PrivateWorkerClient, supervisor))
        try:
            with pytest.raises(SupervisorOpenRejectedError) as raised:
                await manager.source_info(_scope("F1"))
            assert raised.value is rejection
            remove.assert_called_once()
        finally:
            await manager.close_all()

    asyncio.run(exercise())


def _scope(file_id: str) -> ViewerScope:
    return ViewerScope(team_id="T1", user_id="U1", file_id=file_id)
