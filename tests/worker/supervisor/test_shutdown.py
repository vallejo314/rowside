"""Check that private-API shutdown attempts cleanup for both database and file workers."""

import asyncio
from typing import cast
from unittest.mock import AsyncMock, Mock

import pytest

from rowside.worker.container.lifecycle import ContainerLifecycle
from rowside.worker.db_supervisor import DatabaseWorkerSupervisor
from rowside.worker.errors import WorkerProcessError
from rowside.worker.supervisor import api as supervisor_api
from rowside.worker.supervisor.api import create_supervisor_app
from rowside.worker.supervisor.manager import WorkerSupervisor


@pytest.mark.parametrize("kind", ["file", "database"])
def test_idle_cleanup_retries_after_failure_and_stops_at_shutdown(
    monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture, kind: str
) -> None:
    async def exercise() -> None:
        retried = asyncio.Event()
        calls = 0
        first_background_call = 2 if kind == "file" else 1

        async def reap() -> None:
            nonlocal calls
            calls += 1
            if calls == first_background_call:
                raise WorkerProcessError("temporary cleanup failure")
            if calls > first_background_call:
                retried.set()

        files = Mock(reap_idle=AsyncMock(), close_all=AsyncMock())
        databases = Mock(reap_idle=AsyncMock(), close_all=AsyncMock())
        target = files if kind == "file" else databases
        target.reap_idle = AsyncMock(side_effect=reap)
        monkeypatch.setattr(supervisor_api, "_REAP_INTERVAL_SECONDS", 0)
        app = create_supervisor_app(
            cast(WorkerSupervisor, files),
            api_token="s" * 32,
            database_supervisor=cast(DatabaseWorkerSupervisor, databases),
        )
        async with app.router.lifespan_context(app):
            await asyncio.wait_for(retried.wait(), 1)
        stopped_at = calls
        await asyncio.sleep(0)
        assert calls == stopped_at
        files.close_all.assert_awaited_once()
        databases.close_all.assert_awaited_once()
        label = "row" if kind == "file" else "database"
        assert f"Could not reap idle {label} workers" in caplog.text

    asyncio.run(exercise())


def test_database_cleanup_failure_does_not_skip_file_workers() -> None:
    async def exercise() -> None:
        files = Mock(reap_idle=AsyncMock(), close_all=AsyncMock())
        databases = Mock(reap_idle=AsyncMock(), close_all=AsyncMock(side_effect=WorkerProcessError("database cleanup")))
        app = create_supervisor_app(
            cast(WorkerSupervisor, files),
            api_token="s" * 32,
            database_supervisor=cast(DatabaseWorkerSupervisor, databases),
        )
        with pytest.raises(WorkerProcessError, match="database cleanup"):
            async with app.router.lifespan_context(app):
                pass
        files.close_all.assert_awaited_once()
        databases.close_all.assert_awaited_once()

    asyncio.run(exercise())


def test_initial_reap_failure_still_closes_both_supervisors() -> None:
    async def exercise() -> None:
        files = Mock(reap_idle=AsyncMock(side_effect=WorkerProcessError("initial reap")), close_all=AsyncMock())
        databases = Mock(reap_idle=AsyncMock(), close_all=AsyncMock())
        app = create_supervisor_app(
            cast(WorkerSupervisor, files),
            api_token="s" * 32,
            database_supervisor=cast(DatabaseWorkerSupervisor, databases),
        )
        with pytest.raises(WorkerProcessError, match="initial reap"):
            async with app.router.lifespan_context(app):
                pass
        files.close_all.assert_awaited_once()
        databases.close_all.assert_awaited_once()

    asyncio.run(exercise())


def test_repeated_cancellation_cannot_interrupt_lifespan_cleanup() -> None:
    async def exercise() -> None:
        entered, release = asyncio.Event(), asyncio.Event()
        finished = asyncio.Event()

        async def close_files() -> None:
            entered.set()
            await release.wait()
            finished.set()

        files = Mock(reap_idle=AsyncMock(), close_all=AsyncMock(side_effect=close_files))
        databases = Mock(reap_idle=AsyncMock(), close_all=AsyncMock())
        app = create_supervisor_app(
            cast(WorkerSupervisor, files),
            api_token="s" * 32,
            database_supervisor=cast(DatabaseWorkerSupervisor, databases),
        )

        async def lifetime() -> None:
            async with app.router.lifespan_context(app):
                pass

        closing = asyncio.create_task(lifetime())
        await asyncio.wait_for(entered.wait(), 1)
        closing.cancel()
        await asyncio.sleep(0)
        closing.cancel()
        release.set()
        with pytest.raises(asyncio.CancelledError):
            await closing
        assert finished.is_set()
        databases.close_all.assert_awaited_once()

    asyncio.run(exercise())


def test_lifespan_waits_for_scheduled_late_container_cleanup(monkeypatch: pytest.MonkeyPatch) -> None:
    async def exercise() -> None:
        entered, release, removed = asyncio.Event(), asyncio.Event(), asyncio.Event()
        lifecycle = ContainerLifecycle("synthetic-late-worker", {})
        created = asyncio.create_task(asyncio.sleep(0, result=Mock()))

        async def late_cleanup(_created: object) -> None:
            entered.set()
            await release.wait()
            removed.set()

        monkeypatch.setattr(lifecycle, "_finish_late_create", late_cleanup)

        async def close_databases() -> None:
            lifecycle._schedule_late_cleanup(created)
            await entered.wait()

        files = Mock(reap_idle=AsyncMock(), close_all=AsyncMock())
        databases = Mock(reap_idle=AsyncMock(), close_all=AsyncMock(side_effect=close_databases))
        app = create_supervisor_app(
            cast(WorkerSupervisor, files),
            api_token="s" * 32,
            database_supervisor=cast(DatabaseWorkerSupervisor, databases),
        )

        async def lifetime() -> None:
            async with app.router.lifespan_context(app):
                pass
            assert removed.is_set(), "Shutdown returned before scheduled cleanup finished"

        closing = asyncio.create_task(lifetime())
        try:
            await asyncio.wait_for(entered.wait(), 1)
            with pytest.raises(TimeoutError):
                await asyncio.wait_for(asyncio.shield(closing), 0.05)
            release.set()
            await closing
        finally:
            release.set()
            await asyncio.gather(closing, created, return_exceptions=True)
            if lifecycle._late_cleanup_task is not None:
                await lifecycle._late_cleanup_task

    asyncio.run(exercise())
