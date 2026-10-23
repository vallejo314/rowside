"""Check PostgreSQL query acceptance and bounded snapshot transfer."""

from collections.abc import Iterator
from contextlib import contextmanager
from dataclasses import dataclass
from decimal import Decimal
from typing import Any, cast

import psycopg
import pytest

from rowside.data.pg_query import materialize_pg_read, validate_pg_read
from rowside.data.pg_snapshot import PgSnapshotStore
from rowside.data.snapshot_query import fetch_snapshot_rows
from rowside.domain.query_errors import InvalidSqlError, SqlSnapshotTooLargeError, UnknownSqlSnapshotError
from rowside.domain.row_request import RowRequest, SortKey
from rowside.domain.schema import Column


@pytest.mark.parametrize(
    "sql",
    [
        "SELECT 1",
        "-- comment ;\nSELECT ';' AS semicolon",
        "WITH a AS (SELECT 1 AS n), b AS (SELECT n FROM a) SELECT sum(n) FROM b",
        "SELECT 1 UNION SELECT 2",
        "SELECT count(*) FROM public.orders",
    ],
)
def test_accepts_read_queries(sql: str) -> None:
    validate_pg_read(sql)


@pytest.mark.parametrize(
    "sql",
    [
        "SELECT 1; SELECT 2",
        "WITH x AS (DELETE FROM orders RETURNING *) SELECT * FROM x",
        "WITH x AS (SELECT 1 INTO copy) SELECT * FROM x",
        "SELECT * FROM orders FOR UPDATE",
        "SELECT 1 INTO copy",
        "UPDATE orders SET total = 0",
        "SELECT pg_sleep(1)",
        "SELECT repeat('x', 100000000)",
        "SELECT string_agg(status, '') FROM orders",
        "SELECT array_agg(status) FROM orders",
        "SELECT jsonb_agg(status) FROM orders",
        "SELECT concat(status, status) FROM orders",
        "SELECT status || status FROM orders",
        "SELECT public.side_effect()",
        "SELECT * FROM pg_proc",
        "BEGIN READ WRITE",
        "VACUUM",
    ],
)
def test_rejects_write_capable_queries(sql: str) -> None:
    with pytest.raises(InvalidSqlError):
        validate_pg_read(sql)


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
    store = PgSnapshotStore()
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
    import rowside.data.pg_query as pg_query

    monkeypatch.setattr(pg_query, "MAX_PG_ROWS", 2)
    source = _Connection([(1,), (2,), (3,), (4,)])
    store = PgSnapshotStore()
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
    store = PgSnapshotStore()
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
    store = PgSnapshotStore()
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
    store = PgSnapshotStore()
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


def test_viewer_limit_applies_across_sessions_without_evicting_other_viewers() -> None:
    store = PgSnapshotStore()
    ids = {name: f"{index:032x}" for index, name in enumerate(("other", "a1", "a2", "a3"), start=1)}
    try:
        for name, owner, viewer_key in (
            ("other", "session-b", "team:user-b"),
            ("a1", "session-a1", "team:user-a"),
            ("a2", "session-a2", "team:user-a"),
            ("a3", "session-a3", "team:user-a"),
        ):
            result_id = ids[name]
            store.publish(
                owner=owner,
                viewer_key=viewer_key,
                resource_id="demo",
                result_id=result_id,
                columns=(Column(name="value", data_type="INTEGER"),),
                table_name=f"spv_result_{result_id}",
                order_column=f"spv_order_{result_id}",
                connection=store.new_connection(result_id),
                size_bytes=1,
            )
        with store.acquire("session-b", "demo", ids["other"]):
            pass
        with pytest.raises(UnknownSqlSnapshotError):
            with store.acquire("session-a1", "demo", ids["a1"]):
                pass
        with store.acquire("session-a3", "demo", ids["a3"]):
            pass
    finally:
        store.close()


def test_invalid_first_page_preserves_existing_snapshots() -> None:
    store = PgSnapshotStore()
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
