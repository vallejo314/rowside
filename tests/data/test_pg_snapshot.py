"""Check PostgreSQL transfer, snapshot ownership, and failed-read cleanup."""

import json
from collections.abc import Iterator
from contextlib import contextmanager
from dataclasses import dataclass
from decimal import Decimal
from typing import Any, cast
from unittest.mock import Mock

import duckdb
import psycopg
import pytest

from rowside.data.db_snapshot import DatabaseSnapshotStore
from rowside.data.pg_snapshot import materialize_pg_read
from rowside.data.snapshot_query import fetch_snapshot_rows
from rowside.domain.db_query import (
    DatabaseAccessDeniedError,
    DatabaseQueryInterruptedError,
    DatabaseSourceUnavailableError,
)
from rowside.domain.query_errors import InvalidSqlError, SqlSnapshotTooLargeError, UnknownSqlSnapshotError
from rowside.domain.row_request import RowRequest, SortKey


@dataclass
class _Description:
    name: str
    type_code: int
    precision: int | None = None
    scale: int | None = None


class _Cursor:
    def __init__(self, rows: list[tuple[object, ...]]) -> None:
        self.rows = rows
        self.description = [_Description("value", 23)]
        self.fetch_sizes: list[int] = []
        self.guarded_sql: str | None = None
        self.guard_result = 0

    def __enter__(self) -> "_Cursor":
        return self

    def __exit__(self, *_args: object) -> None:
        pass

    def execute(self, sql: str) -> None:
        if "spv_guard_" in sql:
            self.guarded_sql = sql

    def fetchmany(self, size: int) -> list[tuple[object, ...]]:
        self.fetch_sizes.append(size)
        batch, self.rows = self.rows[:size], self.rows[size:]
        if self.guarded_sql is None:
            return batch
        return [(None, self.guard_result) if self.guard_result else (*row, 0) for row in batch]


class _Connection:
    def __init__(self, rows: list[tuple[object, ...]]) -> None:
        self.commands: list[str] = []
        self.result = _Cursor(rows)

    @contextmanager
    def transaction(self) -> Iterator[None]:
        yield

    def execute(self, sql: str, _parameters: object = None) -> "_Connection":
        self.commands.append(sql)
        return self

    def fetchone(self) -> tuple[bool]:
        return (False,)

    def cursor(self, *, name: str) -> _Cursor:
        assert name.startswith("rowside_")
        return self.result


def test_streamed_result_is_stable_and_owner_bound() -> None:
    source = _Connection([(1,), (2,), (3,)])
    store = DatabaseSnapshotStore()
    result_id = materialize_pg_read(
        cast(psycopg.Connection[Any], source),
        "SELECT value FROM orders",
        owner="viewer-a",
        viewer_key="team:user-a",
        resource_id="demo",
        store=store,
    )
    source.result.rows[:] = [(99,)]
    with store.acquire("viewer-a", "demo", result_id) as (snapshot, local):
        block = fetch_snapshot_rows(RowRequest(start_row=0, end_row=10), snapshot, connection=local)
    assert [row[0] for row in block.rows] == [1, 2, 3]
    assert source.commands[0] == "SET TRANSACTION READ ONLY"
    assert source.result.fetch_sizes == [1, 1, 1, 1]
    assert source.result.guarded_sql is not None
    assert 'octet_length(q."value"::text)' in source.result.guarded_sql
    with pytest.raises(UnknownSqlSnapshotError):
        with store.acquire("viewer-b", "demo", result_id):
            pass
    with pytest.raises(UnknownSqlSnapshotError):
        with store.acquire("viewer-a", "other", result_id):
            pass
    store.close()


def test_large_result_stops_after_first_bounded_batch(monkeypatch: pytest.MonkeyPatch) -> None:
    import rowside.data.pg_snapshot as pg_snapshot

    monkeypatch.setattr(pg_snapshot, "MAX_ROWS", 2)
    source = _Connection([(1,), (2,), (3,), (4,)])
    store = DatabaseSnapshotStore()
    with pytest.raises(SqlSnapshotTooLargeError, match="rows"):
        materialize_pg_read(
            cast(psycopg.Connection[Any], source),
            "SELECT value FROM orders",
            owner="a",
            viewer_key="team:user-a",
            resource_id="demo",
            store=store,
        )
    assert source.result.fetch_sizes == [1, 1, 1]
    store.close()


def test_server_guard_rejects_oversized_cell_before_python_receives_it() -> None:
    source = _Connection([("large",)])
    source.result.description = [_Description("value", 25)]
    source.result.guard_result = 1
    store = DatabaseSnapshotStore()
    try:
        with pytest.raises(SqlSnapshotTooLargeError, match="cell over 256 KiB"):
            materialize_pg_read(
                cast(psycopg.Connection[Any], source),
                "SELECT value FROM orders",
                owner="viewer-a",
                viewer_key="team:user-a",
                resource_id="demo",
                store=store,
            )
        assert source.result.fetch_sizes == [1]
        assert source.result.guarded_sql is not None
    finally:
        store.close()


def test_server_guard_rejects_wide_row_before_python_receives_it() -> None:
    source = _Connection([("large",)])
    source.result.description = [_Description("value", 25)]
    source.result.guard_result = 2
    store = DatabaseSnapshotStore()
    try:
        with pytest.raises(SqlSnapshotTooLargeError, match="row over 2 MiB"):
            materialize_pg_read(
                cast(psycopg.Connection[Any], source),
                "SELECT value FROM orders",
                owner="viewer-a",
                viewer_key="team:user-a",
                resource_id="demo",
                store=store,
            )
        assert source.result.fetch_sizes == [1]
    finally:
        store.close()


@pytest.mark.parametrize("precision,scale", [(40, 0), (None, None)])
def test_wide_numeric_is_stored_losslessly_as_text(precision: int | None, scale: int | None) -> None:
    value = Decimal("9" * 40)
    source = _Connection([(value,)])
    source.result.description = [_Description("value", 1700, precision=precision, scale=scale)]
    store = DatabaseSnapshotStore()
    try:
        result_id = materialize_pg_read(
            cast(psycopg.Connection[Any], source),
            "SELECT value FROM orders",
            owner="viewer-a",
            viewer_key="team:user-a",
            resource_id="demo",
            store=store,
        )
        with store.acquire("viewer-a", "demo", result_id) as (snapshot, local):
            block = fetch_snapshot_rows(RowRequest(start_row=0, end_row=1), snapshot, connection=local)
        assert block.columns[0].data_type == "VARCHAR"
        assert block.rows == ((str(value),),)
    finally:
        store.close()


def test_invalid_first_page_preserves_existing_snapshots() -> None:
    store = DatabaseSnapshotStore()
    try:
        first = materialize_pg_read(
            cast(psycopg.Connection[Any], _Connection([(1,)])),
            "SELECT value FROM orders",
            owner="viewer-a",
            viewer_key="team:user-a",
            resource_id="demo",
            store=store,
        )
        second = materialize_pg_read(
            cast(psycopg.Connection[Any], _Connection([(2,)])),
            "SELECT value FROM orders",
            owner="viewer-a",
            viewer_key="team:user-a",
            resource_id="demo",
            store=store,
        )
        with pytest.raises(InvalidSqlError):
            materialize_pg_read(
                cast(psycopg.Connection[Any], _Connection([(3,)])),
                "SELECT value FROM orders",
                owner="viewer-a",
                viewer_key="team:user-a",
                resource_id="demo",
                store=store,
                first_page=RowRequest(start_row=0, end_row=1, sorts=(SortKey(column="missing", direction="asc"),)),
            )
        with store.acquire("viewer-a", "demo", first):
            pass
        with store.acquire("viewer-a", "demo", second):
            pass
    finally:
        store.close()


@pytest.mark.parametrize(
    "source_error,expected_error",
    [
        (psycopg.errors.QueryCanceled("cancelled"), DatabaseQueryInterruptedError),
        (psycopg.errors.InsufficientPrivilege("denied"), DatabaseAccessDeniedError),
        (psycopg.OperationalError("lost"), DatabaseSourceUnavailableError),
    ],
)
def test_failed_transfer_closes_unpublished_snapshot(
    source_error: Exception, expected_error: type[Exception], monkeypatch: pytest.MonkeyPatch
) -> None:
    source = _Connection([(1,), (2,)])
    monkeypatch.setattr(source.result, "fetchmany", Mock(side_effect=[[(1, 0)], source_error]))
    store = DatabaseSnapshotStore()
    local = store.new_connection("failed-read")
    monkeypatch.setattr(store, "new_connection", lambda _result_id: local)
    publish = Mock(wraps=store.publish)
    monkeypatch.setattr(store, "publish", publish)
    try:
        with pytest.raises(expected_error):
            materialize_pg_read(
                cast(psycopg.Connection[Any], source),
                "SELECT value FROM orders",
                owner="viewer-a",
                viewer_key="team:user-a",
                resource_id="demo",
                store=store,
            )
        publish.assert_not_called()
        with pytest.raises(duckdb.ConnectionException, match="closed"):
            local.execute("SELECT 1")
    finally:
        local.close()
        store.close()


@pytest.mark.parametrize("type_code", [114, 3802], ids=["json", "jsonb"])
@pytest.mark.parametrize("value", ["café", "123", "true", "null", '{"name":"value"}'])
def test_json_scalar_strings_remain_strings(type_code: int, value: str) -> None:
    source = _Connection([(value,)])
    source.result.description = [_Description("value", type_code)]
    store = DatabaseSnapshotStore()
    try:
        result_id = materialize_pg_read(
            cast(psycopg.Connection[Any], source),
            "SELECT value FROM orders",
            owner="session",
            viewer_key="team:user",
            resource_id="demo",
            store=store,
        )
        with store.acquire("session", "demo", result_id) as (snapshot, local):
            block = fetch_snapshot_rows(RowRequest(start_row=0, end_row=1), snapshot, connection=local)
        assert block.columns[0].data_type == "JSON"
        assert json.loads(str(block.rows[0][0])) == value
    finally:
        store.close()


@pytest.mark.parametrize("rows", [[], [(1,)]], ids=["empty-result", "after-last-row"])
def test_late_end_of_stream_does_not_publish(rows: list[tuple[object, ...]], monkeypatch: pytest.MonkeyPatch) -> None:
    elapsed = 0.0
    source = _Connection(rows)
    fetchmany = source.result.fetchmany

    def delayed_end(size: int) -> list[tuple[object, ...]]:
        nonlocal elapsed
        batch = fetchmany(size)
        if not batch:
            elapsed = 26.0
        return batch

    monkeypatch.setattr(source.result, "fetchmany", delayed_end)
    monkeypatch.setattr("rowside.data.pg_snapshot.monotonic", lambda: elapsed)
    store = DatabaseSnapshotStore()
    local = store.new_connection("late-read")
    monkeypatch.setattr(store, "new_connection", lambda _result_id: local)
    publish = Mock(wraps=store.publish)
    monkeypatch.setattr(store, "publish", publish)
    try:
        with pytest.raises(DatabaseQueryInterruptedError, match="deadline"):
            materialize_pg_read(
                cast(psycopg.Connection[Any], source),
                "SELECT value FROM orders",
                owner="session",
                viewer_key="team:user",
                resource_id="demo",
                store=store,
            )
        publish.assert_not_called()
        with pytest.raises(duckdb.ConnectionException, match="closed"):
            local.execute("SELECT 1")
    finally:
        local.close()
        store.close()
