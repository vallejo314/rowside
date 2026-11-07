"""Keep file-worker and staged-source ownership through interrupted lifecycle operations."""

import asyncio
import os
from pathlib import Path
from typing import cast
from unittest.mock import AsyncMock, Mock

import pytest

from rowside.domain.schema import ResultSchema
from rowside.domain.source_reader import ParquetReader
from rowside.worker.errors import SupervisorCapacityError, WorkerProcessError
from rowside.worker.supervisor.manager import SupervisorWorker, WorkerSupervisor


def test_failed_start_is_closed_without_deleting_the_callers_staged_source(tmp_path: Path) -> None:
    async def exercise() -> None:
        source = _source(tmp_path, "a" * 32)
        worker = _worker()
        worker.start.side_effect = WorkerProcessError("startup failed")
        supervisor = WorkerSupervisor(tmp_path, worker_factory=lambda _path, _reader: cast(SupervisorWorker, worker))

        with pytest.raises(WorkerProcessError, match="startup failed"):
            await supervisor.open("a" * 32, ParquetReader())
        worker.close.assert_awaited_once()
        assert source.exists()
        await supervisor.close_all()
        worker.close.assert_awaited_once()
        assert source.exists()

    asyncio.run(exercise())


def test_cancelled_start_finishes_cleanup_without_taking_source_ownership(tmp_path: Path) -> None:
    async def exercise() -> None:
        source = _source(tmp_path, "a" * 32)
        worker = _worker()
        began, closing, release = asyncio.Event(), asyncio.Event(), asyncio.Event()

        async def start() -> None:
            began.set()
            await asyncio.Event().wait()

        async def close() -> None:
            closing.set()
            await release.wait()

        worker.start.side_effect = start
        worker.close.side_effect = close
        supervisor = WorkerSupervisor(tmp_path, worker_factory=lambda _path, _reader: cast(SupervisorWorker, worker))
        opening = asyncio.create_task(supervisor.open("a" * 32, ParquetReader()))
        try:
            await asyncio.wait_for(began.wait(), 1)
            opening.cancel()
            async with asyncio.timeout(1):
                while not closing.is_set() and not opening.done():
                    await asyncio.sleep(0)
            assert closing.is_set()
            opening.cancel()
            release.set()
            with pytest.raises(asyncio.CancelledError):
                await opening
            assert source.exists()
            await supervisor.close_all()
            worker.close.assert_awaited_once()
        finally:
            release.set()
            opening.cancel()
            await asyncio.gather(opening, return_exceptions=True)

    asyncio.run(exercise())


def test_failed_start_cleanup_is_retained_without_reusing_it_or_bypassing_capacity(tmp_path: Path) -> None:
    async def exercise() -> None:
        source = _source(tmp_path, "a" * 32)
        _source(tmp_path, "b" * 32)
        worker = _worker()
        worker.start.side_effect = WorkerProcessError("startup failed")
        worker.close.side_effect = WorkerProcessError("cleanup failed")
        factory = Mock(return_value=worker)
        supervisor = WorkerSupervisor(tmp_path, max_workers=1, worker_factory=factory, wall_clock=lambda: 10_000)
        os.utime(source, (0, 0))
        os.utime(source.parent, (0, 0))

        with pytest.raises(WorkerProcessError, match="startup failed"):
            await supervisor.open("a" * 32, ParquetReader())
        worker.close.assert_awaited_once()
        await supervisor.reap_idle()
        assert source.exists()
        with pytest.raises(WorkerProcessError, match="cleanup"):
            await supervisor.open("a" * 32, ParquetReader())
        with pytest.raises(SupervisorCapacityError):
            await supervisor.open("b" * 32, ParquetReader())
        factory.assert_called_once()
        worker.close.side_effect = None
        await supervisor.close_all()
        assert source.exists()

    asyncio.run(exercise())


def test_failed_close_does_not_return_a_dead_session_on_reopen(tmp_path: Path) -> None:
    async def exercise() -> None:
        _source(tmp_path, "a" * 32)
        worker = _worker()
        factory = Mock(return_value=worker)
        supervisor = WorkerSupervisor(tmp_path, worker_factory=factory)
        session_id = await supervisor.open("a" * 32, ParquetReader())
        worker.close.side_effect = WorkerProcessError("cleanup failed")
        with pytest.raises(WorkerProcessError):
            await supervisor.close(session_id)
        with pytest.raises(WorkerProcessError, match="cleanup"):
            await supervisor.open("a" * 32, ParquetReader())
        factory.assert_called_once()
        worker.close.side_effect = None
        await supervisor.close_all()

    asyncio.run(exercise())


def test_missing_source_directory_does_not_prevent_retiring_a_closed_worker(tmp_path: Path) -> None:
    async def exercise() -> None:
        source = _source(tmp_path, "a" * 32)
        worker = _worker()
        supervisor = WorkerSupervisor(tmp_path, worker_factory=lambda _path, _reader: cast(SupervisorWorker, worker))
        session_id = await supervisor.open("a" * 32, ParquetReader())
        source.unlink()
        source.parent.rmdir()

        await supervisor.close(session_id)
        await supervisor.close_all()
        worker.close.assert_awaited_once()

    asyncio.run(exercise())


@pytest.mark.parametrize("operation", ["reap", "queued-request"])
def test_busy_worker_does_not_expire_while_its_request_holds_the_lock(tmp_path: Path, operation: str) -> None:
    async def exercise() -> None:
        source = _source(tmp_path, "a" * 32)
        worker = _worker()
        clock = [0.0]
        entered, release = asyncio.Event(), asyncio.Event()
        calls = 0

        async def fetch_schema() -> ResultSchema:
            nonlocal calls
            calls += 1
            if calls == 1:
                entered.set()
                await release.wait()
            return ResultSchema(columns=())

        worker.fetch_schema.side_effect = fetch_schema
        supervisor = WorkerSupervisor(
            tmp_path,
            idle_seconds=10,
            clock=lambda: clock[0],
            worker_factory=lambda _path, _reader: cast(SupervisorWorker, worker),
        )
        session_id = await supervisor.open("a" * 32, ParquetReader())
        first = asyncio.create_task(supervisor.fetch_schema(session_id))
        second: asyncio.Task[object] | None = None
        try:
            await asyncio.wait_for(entered.wait(), 1)
            clock[0] = 11
            if operation == "reap":
                second = asyncio.create_task(supervisor.reap_idle())
            else:
                second = asyncio.create_task(supervisor.fetch_schema(session_id))
            await asyncio.sleep(0)
            release.set()
            await asyncio.gather(first, second)
            assert source.exists()
            worker.close.assert_not_awaited()
            clock[0] = 20
            await supervisor.reap_idle()
            worker.close.assert_not_awaited()
            clock[0] = 22
            await supervisor.reap_idle()
            worker.close.assert_awaited_once()
        finally:
            release.set()
            first.cancel()
            if second is not None:
                second.cancel()
                await asyncio.gather(first, second, return_exceptions=True)
            else:
                await asyncio.gather(first, return_exceptions=True)
            await supervisor.close_all()

    asyncio.run(exercise())


@pytest.mark.parametrize("all_workers", [False, True], ids=["close-one", "close-all"])
def test_cancelled_close_finishes_worker_and_source_cleanup(tmp_path: Path, all_workers: bool) -> None:
    async def exercise() -> None:
        first_source, second_source = _source(tmp_path, "a" * 32), _source(tmp_path, "b" * 32)
        first, second = _worker(), _worker()
        workers = {"a" * 32: first, "b" * 32: second}
        supervisor = WorkerSupervisor(
            tmp_path, worker_factory=lambda path, _reader: cast(SupervisorWorker, workers[path.parent.name])
        )
        first_id = await supervisor.open("a" * 32, ParquetReader())
        await supervisor.open("b" * 32, ParquetReader())
        entered, release = asyncio.Event(), asyncio.Event()

        async def close() -> None:
            entered.set()
            await release.wait()
            first.is_running = False

        first.close.side_effect = close
        operation = supervisor.close_all() if all_workers else supervisor.close(first_id)
        closing = asyncio.create_task(operation)
        try:
            await asyncio.wait_for(entered.wait(), 1)
            closing.cancel()
            await asyncio.sleep(0)
            closing.cancel()
            release.set()
            with pytest.raises(asyncio.CancelledError):
                await closing
            assert not first_source.exists()
            assert second_source.exists() is not all_workers
            first.close.assert_awaited_once()
            assert second.close.await_count == int(all_workers)
        finally:
            release.set()
            await asyncio.gather(closing, return_exceptions=True)
            await supervisor.close_all()

    asyncio.run(exercise())


@pytest.mark.skipif(os.name != "nt", reason="Windows resolves existing directory casing from the filesystem")
def test_retired_source_mapping_uses_the_requested_key_not_filesystem_casing(tmp_path: Path) -> None:
    async def exercise() -> None:
        _source(tmp_path, "A" * 32)
        factory = Mock(side_effect=[_worker(), _worker()])
        supervisor = WorkerSupervisor(tmp_path, worker_factory=factory)
        first_id = await supervisor.open("a" * 32, ParquetReader())
        await supervisor.close(first_id)
        _source(tmp_path, "a" * 32)

        second_id = await supervisor.open("a" * 32, ParquetReader())

        assert (await supervisor.fetch_schema(second_id)).columns == ()
        assert factory.call_count == 2
        await supervisor.close_all()

    asyncio.run(exercise())


def _source(root: Path, key: str) -> Path:
    directory = root / key
    directory.mkdir()
    source = directory / "source"
    source.write_bytes(b"synthetic")
    return source


def _worker() -> Mock:
    worker = Mock(is_running=False)

    async def start() -> Mock:
        worker.is_running = True
        return worker

    async def close() -> None:
        worker.is_running = False

    worker.start = AsyncMock(side_effect=start)
    worker.close = AsyncMock(side_effect=close)
    worker.fetch_schema = AsyncMock(return_value=ResultSchema(columns=()))
    return worker
