"""Check guarded StarRocks transfer into shared snapshots."""

from collections import deque
from decimal import Decimal
from typing import Any, cast
from unittest.mock import Mock
from uuid import UUID

import pymysql
import pytest
from pymysql.constants import FIELD_TYPE

from rowside.data.db_snapshot import DatabaseSnapshotStore
from rowside.data.snapshot_query import fetch_snapshot_rows
from rowside.data.starrocks_snapshot import _column_type, _guarded_query, materialize_starrocks_read
from rowside.domain.db_query import DatabaseQueryInterruptedError
from rowside.domain.query_errors import InvalidSqlError, SqlSnapshotTooLargeError, UnknownSqlSnapshotError
from rowside.domain.row_request import RowRequest


class _Cursor:
    def __init__(self, connection: "_Connection", *, streaming: bool) -> None:
        self.connection = connection
        self.streaming = streaming
        self.description = connection.description
        self.rows = deque(connection.rows)

    def __enter__(self) -> "_Cursor":
        return self

    def __exit__(self, *_args: object) -> None:
        pass

    def execute(self, sql: str) -> None:
        self.connection.statements.append(sql)

    def fetchone(self) -> tuple[object, ...] | None:
        if self.streaming:
            self.connection.fetch_count += 1
        if not self.rows:
            return None
        return self.rows.popleft()


class _Connection:
    def __init__(self, rows: tuple[tuple[object, ...], ...]) -> None:
        self.description: tuple[tuple[object, ...], ...] = (
            ("number", FIELD_TYPE.LONGLONG, None, None, None, None, True),
            ("amount", FIELD_TYPE.NEWDECIMAL, None, None, 16, 2, True),
            ("note", FIELD_TYPE.VAR_STRING, None, None, None, None, True),
        )
        self.rows = rows
        self.statements: list[str] = []
        self.fetch_count = 0

    def cursor(self, cursorclass: Any = None) -> _Cursor:
        return _Cursor(self, streaming=cursorclass is not None)


def test_starrocks_snapshot_preserves_large_int_decimal_unicode_and_null() -> None:
    huge = (1 << 100) + 7
    connection = _Connection(((huge, Decimal("12.30"), "café", 0), (0, None, None, 0)))
    store = DatabaseSnapshotStore()
    first = RowRequest(start_row=0, end_row=10)
    try:
        result_id = materialize_starrocks_read(
            cast(pymysql.connections.Connection, connection),
            "SELECT number, amount, note FROM orders",
            database="rowside_demo",
            owner="session",
            viewer_key="T123:U123",
            resource_id="warehouse",
            store=store,
            first_page=first,
        )
        with store.acquire("session", "warehouse", result_id) as (snapshot, local):
            block = fetch_snapshot_rows(first, snapshot, connection=local)
        assert [column.data_type for column in block.columns] == ["HUGEINT", "DECIMAL(12,2)", "VARCHAR"]
        assert block.rows == ((str(huge), "12.30", "café"), (0, None, None))
        assert "CASE WHEN guarded." in connection.statements[1]
        assert "LIMIT 10001" in connection.statements[1]
        assert "LENGTH(CAST(q." in connection.statements[1]
    finally:
        store.close()


def test_starrocks_guard_marker_rejects_oversized_cells_before_publish() -> None:
    connection = _Connection(((None, None, None, 1),))
    store = DatabaseSnapshotStore()
    try:
        with pytest.raises(SqlSnapshotTooLargeError, match="cell over"):
            materialize_starrocks_read(
                cast(pymysql.connections.Connection, connection),
                "SELECT * FROM orders",
                database="rowside_demo",
                owner="session",
                viewer_key="T123:U123",
                resource_id="warehouse",
                store=store,
            )
    finally:
        store.close()


def test_starrocks_snapshot_publishes_exact_row_limit_in_order(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr("rowside.data.starrocks_snapshot.monotonic", lambda: 0.0)
    connection = _Connection(tuple((index, None, None, 0) for index in range(10_000)))
    store = DatabaseSnapshotStore()
    last = RowRequest(start_row=9_998, end_row=10_000)
    try:
        result_id = materialize_starrocks_read(
            cast(pymysql.connections.Connection, connection),
            "SELECT number, amount, note FROM orders",
            database="rowside_demo",
            owner="session",
            viewer_key="T123:U123",
            resource_id="warehouse",
            store=store,
            first_page=last,
        )
        with store.acquire("session", "warehouse", result_id) as (snapshot, local):
            block = fetch_snapshot_rows(last, snapshot, connection=local)
        assert block.rows == ((9_998, None, None), (9_999, None, None))
    finally:
        store.close()


def test_starrocks_snapshot_discards_rows_after_late_limit_failure(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr("rowside.data.starrocks_snapshot.monotonic", lambda: 0.0)
    result_id = UUID(int=7)
    monkeypatch.setattr("rowside.data.starrocks_snapshot.uuid4", lambda: result_id)
    connection = _Connection(tuple((index, None, None, 0) for index in range(10_001)))
    store = DatabaseSnapshotStore()
    try:
        with pytest.raises(SqlSnapshotTooLargeError, match="more than 10,000 rows"):
            materialize_starrocks_read(
                cast(pymysql.connections.Connection, connection),
                "SELECT number, amount, note FROM orders",
                database="rowside_demo",
                owner="session",
                viewer_key="T123:U123",
                resource_id="warehouse",
                store=store,
            )
        with pytest.raises(UnknownSqlSnapshotError):
            with store.acquire("session", "warehouse", result_id.hex):
                pass
    finally:
        store.close()


@pytest.mark.parametrize(
    "times,expected_writes",
    [
        pytest.param((0.0, 26.0), 0, id="before-copy"),
        pytest.param((0.0, 0.0, 26.0), 1, id="after-flush"),
    ],
)
def test_starrocks_deadline_rejects_rows_before_and_after_a_flush(
    times: tuple[float, ...], expected_writes: int, monkeypatch: pytest.MonkeyPatch
) -> None:
    ticks = iter(times)
    result_id = UUID(int=9)
    monkeypatch.setattr("rowside.data.starrocks_snapshot.monotonic", lambda: next(ticks))
    monkeypatch.setattr("rowside.data.starrocks_snapshot.uuid4", lambda: result_id)
    monkeypatch.setattr("rowside.data.starrocks_snapshot._INSERT_BATCH_ROWS", 1)
    connection = _Connection(((1, None, None, 0),))
    store = DatabaseSnapshotStore()
    local = store.new_connection(result_id.hex)
    recorded = Mock(wraps=local)
    monkeypatch.setattr(store, "new_connection", lambda _result_id: recorded)
    try:
        with pytest.raises(DatabaseQueryInterruptedError, match="deadline"):
            materialize_starrocks_read(
                cast(pymysql.connections.Connection, connection),
                "SELECT number, amount, note FROM orders",
                database="rowside_demo",
                owner="session",
                viewer_key="T123:U123",
                resource_id="warehouse",
                store=store,
            )
        assert recorded.executemany.call_count == expected_writes
        assert connection.fetch_count == 1
        with pytest.raises(UnknownSqlSnapshotError):
            with store.acquire("session", "warehouse", result_id.hex):
                pass
    finally:
        local.close()
        store.close()


def test_starrocks_snapshot_discards_flushed_rows_when_total_bytes_exceed_limit(monkeypatch: Any) -> None:
    result_id = UUID(int=8)
    monkeypatch.setattr("rowside.data.starrocks_snapshot.uuid4", lambda: result_id)
    note = "x" * 32_000
    connection = _Connection(((None, None, note, 0),) * 525)
    store = DatabaseSnapshotStore()
    try:
        with pytest.raises(SqlSnapshotTooLargeError, match="Result exceeds 16 MiB"):
            materialize_starrocks_read(
                cast(pymysql.connections.Connection, connection),
                "SELECT number, amount, note FROM orders",
                database="rowside_demo",
                owner="session",
                viewer_key="T123:U123",
                resource_id="warehouse",
                store=store,
            )
        with pytest.raises(UnknownSqlSnapshotError):
            with store.acquire("session", "warehouse", result_id.hex):
                pass
    finally:
        store.close()


def test_starrocks_snapshot_publishes_empty_result() -> None:
    store = DatabaseSnapshotStore()
    first = RowRequest(start_row=0, end_row=1)
    try:
        result_id = materialize_starrocks_read(
            cast(pymysql.connections.Connection, _Connection(())),
            "SELECT number, amount, note FROM orders WHERE FALSE",
            database="rowside_demo",
            owner="session",
            viewer_key="T123:U123",
            resource_id="warehouse",
            store=store,
            first_page=first,
        )
        with store.acquire("session", "warehouse", result_id) as (snapshot, local):
            block = fetch_snapshot_rows(first, snapshot, connection=local)
        assert block.rows == ()
    finally:
        store.close()


def test_starrocks_guard_marker_rejects_oversized_rows_before_publish() -> None:
    connection = _Connection(((None, None, None, 2),))
    store = DatabaseSnapshotStore()
    try:
        with pytest.raises(SqlSnapshotTooLargeError, match="row over"):
            materialize_starrocks_read(
                cast(pymysql.connections.Connection, connection),
                "SELECT * FROM orders",
                database="rowside_demo",
                owner="session",
                viewer_key="T123:U123",
                resource_id="warehouse",
                store=store,
            )
    finally:
        store.close()


def test_guard_preserves_output_column_ordering() -> None:
    guarded = _guarded_query("SELECT number FROM orders ORDER BY number DESC", ("number",), "marker")
    assert "ORDER BY guarded.`number` DESC" in guarded


def test_guard_rejects_ordering_by_a_non_output_column() -> None:
    with pytest.raises(InvalidSqlError, match="output columns"):
        _guarded_query("SELECT number FROM orders ORDER BY amount", ("number",), "marker")


@pytest.mark.parametrize(
    ("description", "expected"),
    [
        (("amount", FIELD_TYPE.NEWDECIMAL, None, None, 16, 2, True), "DECIMAL(12,2)"),
        (("whole", FIELD_TYPE.NEWDECIMAL, None, None, 13, 0, True), "DECIMAL(10,0)"),
        (("wide", FIELD_TYPE.NEWDECIMAL, None, None, 42, 2, True), "DECIMAL(38,2)"),
    ],
    ids=["fractional", "whole", "maximum-precision"],
)
def test_decimal_wire_display_width_maps_to_declared_precision(description: tuple[object, ...], expected: str) -> None:
    assert _column_type(description) == expected
