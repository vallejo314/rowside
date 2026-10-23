"""Check PostgreSQL query acceptance and bounded snapshot transfer."""

from collections.abc import Iterator
from contextlib import contextmanager
from dataclasses import dataclass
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

    def __enter__(self) -> "_Cursor":
        return self

    def __exit__(self, *_args: object) -> None:
        pass

    def execute(self, _sql: str) -> None:
        pass

    def fetchmany(self, size: int) -> list[tuple[object, ...]]:
        self.fetch_sizes.append(size)
        batch, self.rows = self.rows[:size], self.rows[size:]
        return batch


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
    assert source.result.fetch_sizes == [32, 32]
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
    assert source.result.fetch_sizes == [32]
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
