"""Check scoped worker reuse, recovery, and independent admissions."""

import asyncio
from pathlib import Path
from typing import cast

import pytest

from slack_parquet_viewer.domain.query_errors import UnknownSqlSnapshotError
from slack_parquet_viewer.domain.query_session import SnapshotRowRequest
from slack_parquet_viewer.domain.schema import ResultSchema
from slack_parquet_viewer.domain.source_reader import FileReader, ParquetReader
from slack_parquet_viewer.domain.viewer_scope import ViewerScope
from slack_parquet_viewer.hosted.file_source import PreparedSlackFile, SlackFilePreparer
from slack_parquet_viewer.hosted.models import ViewerSourceInfo
from slack_parquet_viewer.hosted.query_manager import HostedQueryManager, PrivateWorkerClient
from slack_parquet_viewer.worker.errors import SupervisorOpenRejected, UnknownSupervisorSession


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
        with pytest.raises(UnknownSupervisorSession):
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
        with pytest.raises(SupervisorOpenRejected):
            await manager.fetch_schema(_scope("F1"))
        await manager.close_all()

    asyncio.run(exercise())
    assert list(tmp_path.rglob("source")) == []


def _scope(file_id: str) -> ViewerScope:
    return ViewerScope(team_id="T1", user_id="U1", file_id=file_id)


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
            raise SupervisorOpenRejected("capacity reached")
        return str(self.opens)

    async def fetch_schema(self, session_id: str) -> ResultSchema:
        if self.expire_next:
            self.expire_next = False
            raise UnknownSupervisorSession("expired")
        return ResultSchema(columns=())

    async def fetch_query_rows(self, session_id: str, request: SnapshotRowRequest) -> None:
        raise UnknownSqlSnapshotError("result evicted")

    async def close(self, session_id: str) -> None:
        if self.fail_close:
            raise RuntimeError("Docker unavailable")

    async def aclose(self) -> None:
        pass
