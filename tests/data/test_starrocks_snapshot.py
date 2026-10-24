"""Check guarded StarRocks transfer into shared snapshots."""

from decimal import Decimal
from typing import Any, cast

import pymysql
import pytest
from pymysql.constants import FIELD_TYPE

from rowside.data.db_snapshot import DatabaseSnapshotStore
from rowside.data.snapshot_query import fetch_snapshot_rows
from rowside.data.starrocks_snapshot import _column_type, _guarded_query, materialize_starrocks_read
from rowside.domain.query_errors import InvalidSqlError, SqlSnapshotTooLargeError
from rowside.domain.row_request import RowRequest


class _Cursor:
    def __init__(self, connection: "_Connection", *, streaming: bool) -> None:
        self.connection = connection
        self.streaming = streaming
        self.description = connection.description
        self.rows = list(connection.rows)

    def __enter__(self) -> "_Cursor":
        return self

    def __exit__(self, *_args: object) -> None:
        pass

    def execute(self, sql: str) -> None:
        self.connection.statements.append(sql)

    def fetchone(self) -> tuple[object, ...] | None:
        if not self.rows:
            return None
        return self.rows.pop(0)


class _Connection:
    def __init__(self, rows: tuple[tuple[object, ...], ...]) -> None:
        self.description: tuple[tuple[object, ...], ...] = (
            ("number", FIELD_TYPE.LONGLONG, None, None, None, None, True),
            ("amount", FIELD_TYPE.NEWDECIMAL, None, None, 16, 2, True),
            ("note", FIELD_TYPE.VAR_STRING, None, None, None, None, True),
        )
        self.rows = rows
        self.statements: list[str] = []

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


def test_guard_preserves_output_column_ordering_or_rejects_it() -> None:
    guarded = _guarded_query("SELECT number FROM orders ORDER BY number DESC", ("number",), "marker")
    assert "ORDER BY guarded.`number` DESC" in guarded
    with pytest.raises(InvalidSqlError, match="output columns"):
        _guarded_query("SELECT number FROM orders ORDER BY amount", ("number",), "marker")


def test_decimal_wire_display_width_maps_to_declared_precision() -> None:
    assert _column_type(("amount", FIELD_TYPE.NEWDECIMAL, None, None, 16, 2, True)) == "DECIMAL(12,2)"
    assert _column_type(("whole", FIELD_TYPE.NEWDECIMAL, None, None, 13, 0, True)) == "DECIMAL(10,0)"
    assert _column_type(("wide", FIELD_TYPE.NEWDECIMAL, None, None, 42, 2, True)) == "DECIMAL(38,2)"
