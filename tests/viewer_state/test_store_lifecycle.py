"""Check terminal store closure and ownership of active database work."""

import asyncio
from pathlib import Path
from threading import Event
from unittest.mock import Mock

import duckdb
import pytest

from rowside.domain.saved_view import SavedSource, SavedViewDefinition, SaveViewRequest
from rowside.domain.viewer_scope import ViewerScope
from rowside.viewer_state.store import ViewerStateStore


@pytest.mark.parametrize("opened", [False, True], ids=["unused", "opened"])
def test_closed_store_never_reopens_its_connection(tmp_path: Path, opened: bool) -> None:
    async def exercise() -> None:
        directory = tmp_path / "state"
        store = ViewerStateStore(directory)
        scope = _scope()
        if opened:
            await store.save_view(scope, _view())
        await store.close()
        try:
            with pytest.raises(RuntimeError, match="closed"):
                await store.load(scope)
            if not opened:
                assert not directory.exists()
            else:
                replacement = ViewerStateStore(directory)
                try:
                    assert (await replacement.load(scope)).views[0].name == "Orders"
                finally:
                    await replacement.close()
        finally:
            await store.close()

    asyncio.run(exercise())


def test_cancelled_close_waits_for_connection_cleanup(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    entered, release, finished = Event(), Event(), Event()
    connection = Mock(spec=duckdb.DuckDBPyConnection)

    def close() -> None:
        entered.set()
        assert release.wait(3)
        finished.set()

    connection.close.side_effect = close
    store = ViewerStateStore(tmp_path)
    monkeypatch.setattr(store, "_connection", connection)

    async def exercise() -> None:
        closing = asyncio.create_task(store.close())
        try:
            assert await asyncio.to_thread(entered.wait, 2)
            closing.cancel()
            await asyncio.sleep(0)
            closing.cancel()
            await asyncio.sleep(0)
            assert not closing.done()
            release.set()
            with pytest.raises(asyncio.CancelledError):
                await closing
            assert finished.is_set()
            await store.close()
            connection.close.assert_called_once()
        finally:
            release.set()
            await asyncio.gather(closing, return_exceptions=True)
            await store.close()

    asyncio.run(exercise())


def test_failed_close_can_retry_but_cannot_admit_new_work(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    connection = Mock(spec=duckdb.DuckDBPyConnection)
    connection.close.side_effect = [OSError("close failed"), None]
    store = ViewerStateStore(tmp_path)
    monkeypatch.setattr(store, "_connection", connection)

    async def exercise() -> None:
        with pytest.raises(OSError, match="close failed"):
            await store.close()
        try:
            with pytest.raises(RuntimeError, match="closed"):
                await store.load(_scope())
            connection.execute.assert_not_called()
        finally:
            await store.close()
        await store.close()
        assert connection.close.call_count == 2

    asyncio.run(exercise())


def test_close_finishes_active_work_and_rejects_later_calls(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    store = ViewerStateStore(tmp_path)
    entered, release, closing_entered = Event(), Event(), Event()
    connect, close = store._connect, store._close

    def active_connect() -> duckdb.DuckDBPyConnection:
        connection = connect()
        entered.set()
        assert release.wait(3)
        return connection

    def close_started() -> None:
        closing_entered.set()
        close()

    monkeypatch.setattr(store, "_connect", active_connect)
    monkeypatch.setattr(store, "_close", close_started)

    async def exercise() -> None:
        active = asyncio.create_task(store.load(_scope()))
        assert await asyncio.to_thread(entered.wait, 2)
        closing = asyncio.create_task(store.close())
        late: asyncio.Task[object] | None = None
        try:
            assert await asyncio.to_thread(closing_entered.wait, 2)
            late = asyncio.create_task(store.load(_scope()))
            release.set()
            assert (await active).views == ()
            await closing
            with pytest.raises(RuntimeError, match="closed"):
                await late
        finally:
            release.set()
            await asyncio.gather(active, closing, return_exceptions=True)
            if late is not None:
                await asyncio.gather(late, return_exceptions=True)
            await store.close()

    asyncio.run(exercise())


def _scope() -> ViewerScope:
    return ViewerScope(team_id="T1", user_id="U1", file_id="F1")


def _view() -> SaveViewRequest:
    return SaveViewRequest(
        name="Orders", definition=SavedViewDefinition(source=SavedSource(file_id="F1"), sql="SELECT 1")
    )
