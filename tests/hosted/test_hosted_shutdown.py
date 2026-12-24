"""Check hosted cleanup through the application's lifespan."""

import asyncio
from pathlib import Path
from unittest.mock import AsyncMock, Mock

import pytest

from rowside.hosted import app as hosted_app
from rowside.hosted.db_query_api import DatabaseWorkerClient
from rowside.hosted.query_manager import HostedQueryManager, PrivateWorkerClient
from rowside.viewer_state.store import ViewerStateStore
from tests.factories.hosted_config import HostedPilotConfigFactory


@pytest.mark.parametrize("mixed", [False, True], ids=["ordinary-error", "mixed-cancellation-group"])
def test_shutdown_attempts_every_resource_and_reports_both_failures(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, mixed: bool
) -> None:
    first_error = (
        BaseExceptionGroup("worker cleanup failures", [asyncio.CancelledError(), RuntimeError("workers failed")])
        if mixed
        else RuntimeError("workers failed")
    )
    manager = Mock(spec=HostedQueryManager)
    manager.close_all = AsyncMock(side_effect=first_error)
    database = Mock(spec=DatabaseWorkerClient)
    database.aclose = AsyncMock(side_effect=ValueError("database pool failed"))
    store = Mock(spec=ViewerStateStore)
    store.close = AsyncMock()
    monkeypatch.setattr(hosted_app, "HostedQueryManager", lambda *_args: manager)
    monkeypatch.setattr(hosted_app, "ViewerStateStore", lambda *_args: store)
    app = hosted_app.create_hosted_app(
        HostedPilotConfigFactory.build(oauth_database=tmp_path / "oauth.sqlite3", private_file_root=tmp_path / "files"),
        supervisor_client=Mock(spec=PrivateWorkerClient),
        database_client=database,
    )

    async def exercise() -> None:
        with pytest.raises(BaseExceptionGroup) as raised:
            async with app.router.lifespan_context(app):
                pass
        assert raised.value.exceptions[0] is first_error
        assert str(raised.value.exceptions[1]) == "database pool failed"
        manager.close_all.assert_awaited_once()
        database.aclose.assert_awaited_once()
        store.close.assert_awaited_once()

    asyncio.run(exercise())


def test_cleanup_cancellation_still_closes_remaining_resources(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    manager = Mock(spec=HostedQueryManager)
    manager.close_all = AsyncMock(side_effect=asyncio.CancelledError)
    database = Mock(spec=DatabaseWorkerClient)
    database.aclose = AsyncMock()
    store = Mock(spec=ViewerStateStore)
    store.close = AsyncMock()
    monkeypatch.setattr(hosted_app, "HostedQueryManager", lambda *_args: manager)
    monkeypatch.setattr(hosted_app, "ViewerStateStore", lambda *_args: store)
    app = hosted_app.create_hosted_app(
        HostedPilotConfigFactory.build(oauth_database=tmp_path / "oauth.sqlite3", private_file_root=tmp_path / "files"),
        supervisor_client=Mock(spec=PrivateWorkerClient),
        database_client=database,
    )

    async def exercise() -> None:
        with pytest.raises(asyncio.CancelledError):
            async with app.router.lifespan_context(app):
                pass
        database.aclose.assert_awaited_once()
        store.close.assert_awaited_once()

    asyncio.run(exercise())


def test_repeated_cancellation_does_not_interrupt_hosted_shutdown(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    async def exercise() -> None:
        entered, release = asyncio.Event(), asyncio.Event()

        async def close_workers() -> None:
            entered.set()
            await release.wait()

        manager = Mock(spec=HostedQueryManager)
        manager.close_all = AsyncMock(side_effect=close_workers)
        database = Mock(spec=DatabaseWorkerClient)
        database.aclose = AsyncMock()
        store = Mock(spec=ViewerStateStore)
        store.close = AsyncMock()
        monkeypatch.setattr(hosted_app, "HostedQueryManager", lambda *_args: manager)
        monkeypatch.setattr(hosted_app, "ViewerStateStore", lambda *_args: store)
        app = hosted_app.create_hosted_app(
            HostedPilotConfigFactory.build(
                oauth_database=tmp_path / "oauth.sqlite3", private_file_root=tmp_path / "files"
            ),
            supervisor_client=Mock(spec=PrivateWorkerClient),
            database_client=database,
        )

        async def lifespan() -> None:
            async with app.router.lifespan_context(app):
                pass

        closing = asyncio.create_task(lifespan())
        try:
            await asyncio.wait_for(entered.wait(), 1)
            closing.cancel()
            await asyncio.sleep(0)
            closing.cancel()
            await asyncio.sleep(0)
            assert not closing.done()
            database.aclose.assert_not_awaited()
            release.set()
            with pytest.raises(asyncio.CancelledError):
                await closing
            database.aclose.assert_awaited_once()
            store.close.assert_awaited_once()
        finally:
            release.set()
            await asyncio.gather(closing, return_exceptions=True)

    asyncio.run(exercise())
