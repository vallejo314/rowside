"""Check source release and snapshot cleanup during first-page reads."""

from collections.abc import Iterator
from contextlib import contextmanager
from threading import RLock
from types import SimpleNamespace
from unittest.mock import Mock

import pytest
from pydantic import SecretStr

from rowside.data.db_snapshot import DatabaseSnapshotStore
from rowside.data.sql_snapshot import SqlSnapshot
from rowside.domain.query_session import QueryRunResult
from rowside.domain.row_request import RowRequest
from rowside.domain.schema import Column
from rowside.worker import pg_engine, starrocks_engine
from rowside.worker.db_protocol import DatabaseWorkerRequest, DatabaseWorkerStart


class _PageInterrupted(BaseException):
    pass


@pytest.mark.parametrize("kind", ["postgres", "starrocks"])
@pytest.mark.parametrize("failure", [None, RuntimeError, _PageInterrupted], ids=["success", "error", "interruption"])
def test_run_reads_after_source_release_and_discards_only_failed_result(
    kind: str, failure: type[BaseException] | None, monkeypatch: pytest.MonkeyPatch
) -> None:
    result_id = "b" * 32
    rows = RowRequest(start_row=0, end_row=1)
    request = DatabaseWorkerRequest(
        request_id="a" * 32, owner="owner", viewer_key="viewer", operation="run", sql="SELECT 7", rows=rows
    )
    snapshot = SqlSnapshot(
        result_id=result_id,
        columns=(Column(name="value", data_type="INTEGER"),),
        table_name="result",
        order_column="row_order",
    )
    events: list[str] = []
    source, local = Mock(), Mock()
    active = SimpleNamespace(connection=None, cancelled=False)
    store = Mock(spec=DatabaseSnapshotStore)
    source_released = False
    error = failure("page unavailable") if failure else None

    def release_source() -> None:
        nonlocal source_released
        source_released = True
        events.append("release-source")

    @contextmanager
    def lease() -> Iterator[Mock]:
        try:
            yield source
        finally:
            release_source()

    def materialize(*_args: object, **kwargs: object) -> str:
        assert not source_released and active.connection is source
        assert kwargs["first_page"] == rows
        events.append("materialize")
        return result_id

    @contextmanager
    def acquire(owner: str, resource_id: str, selected_id: str) -> Iterator[tuple[SqlSnapshot, Mock]]:
        assert (owner, resource_id, selected_id) == ("owner", "warehouse", result_id)
        assert source_released and active.connection is None
        events.append("acquire")
        try:
            yield snapshot, local
        finally:
            events.append("release-snapshot")

    def read_page(
        request: RowRequest, selected: SqlSnapshot, _projection: str, *, connection: object
    ) -> list[tuple[int]]:
        assert request == rows and selected is snapshot and connection is local
        events.append("page")
        if error is not None:
            raise error
        return [(7,)]

    store.acquire.side_effect = acquire
    store.remove.side_effect = lambda *_args: events.append("remove")
    source.close.side_effect = release_source
    monkeypatch.setattr("rowside.data.snapshot_query._fetch_page", read_page)
    engine: pg_engine.PgWorkerEngine | starrocks_engine.StarRocksWorkerEngine
    if kind == "postgres":
        engine = pg_engine.PgWorkerEngine.__new__(pg_engine.PgWorkerEngine)
        pool = Mock()
        pool.connection.side_effect = lease
        monkeypatch.setattr(engine, "_pool", pool, raising=False)
        monkeypatch.setattr(engine, "_resource_id", "warehouse", raising=False)
        monkeypatch.setattr(pg_engine, "materialize_pg_read", materialize)
    else:
        engine = starrocks_engine.StarRocksWorkerEngine.__new__(starrocks_engine.StarRocksWorkerEngine)
        start = DatabaseWorkerStart(
            resource_id="warehouse",
            kind="starrocks",
            host="starrocks",
            port=9030,
            database="demo",
            username="reader",
            password=SecretStr("synthetic"),
            transport="starrocks_demo",
        )
        monkeypatch.setattr(engine, "_start", start, raising=False)
        monkeypatch.setattr(starrocks_engine, "connect_starrocks", lambda **_kwargs: source)
        monkeypatch.setattr(starrocks_engine, "materialize_starrocks_read", materialize)
    monkeypatch.setattr(engine, "_store", store, raising=False)
    monkeypatch.setattr(engine, "_lock", RLock(), raising=False)
    monkeypatch.setattr(engine, "_active", {request.request_id: active}, raising=False)

    if error is None:
        result = engine._operation(request)
        assert isinstance(result, QueryRunResult)
        assert result.result_id == result_id and result.block.rows == ((7,),)
        store.remove.assert_not_called()
    else:
        with pytest.raises(type(error)) as caught:
            engine._operation(request)
        assert caught.value is error
        store.remove.assert_called_once_with("owner", "warehouse", result_id)
    expected = ["materialize", "release-source", "acquire", "page", "release-snapshot"]
    assert events == expected + (["remove"] if error else [])
