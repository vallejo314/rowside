"""Check that worker-local SQL results stay fixed and expire predictably."""

from pathlib import Path

import duckdb
import pytest

from slack_parquet_viewer.data.duckdb_connection import open_restricted_source_connection
from slack_parquet_viewer.data.sql_query import InvalidSqlError
from slack_parquet_viewer.data.sql_snapshot import (
    SqlSnapshot,
    SqlSnapshotCache,
    SqlSnapshotTooLargeError,
    UnknownSqlSnapshotError,
)


def test_snapshot_freezes_volatile_sql_across_pages(tmp_path: Path) -> None:
    path = tmp_path / "rows.parquet"
    writer = duckdb.connect(":memory:")
    try:
        writer.sql("SELECT range AS id FROM range(200)").write_parquet(str(path))
    finally:
        writer.close()

    with open_restricted_source_connection(path) as connection:
        connection.read_parquet(str(path)).create_view("data")
        cache = SqlSnapshotCache(connection)
        snapshot = cache.create("SELECT id FROM data ORDER BY random()")
        first = _page_ids(connection, snapshot, 0, 50)
        second = _page_ids(connection, snapshot, 50, 100)
        assert first == _page_ids(connection, snapshot, 0, 50)
        assert len(set(first + second)) == 100
        assert [column.name for column in snapshot.columns] == ["id"]
        ordered = cache.create("SELECT id FROM data ORDER BY id DESC LIMIT 10")
        assert _page_ids(connection, ordered, 0, 10) == list(range(199, 189, -1))
        cache.close()


def test_snapshot_cache_evicts_lru_and_idle_results(tmp_path: Path) -> None:
    path = tmp_path / "rows.parquet"
    writer = duckdb.connect(":memory:")
    try:
        writer.sql("SELECT 1 AS id").write_parquet(str(path))
    finally:
        writer.close()

    now = [0.0]
    with open_restricted_source_connection(path) as connection:
        connection.read_parquet(str(path)).create_view("data")
        cache = SqlSnapshotCache(connection, max_snapshots=2, idle_seconds=10, clock=lambda: now[0])
        first = cache.create("SELECT id FROM data")
        now[0] = 1.0
        second = cache.create("SELECT id + 1 AS id FROM data")
        now[0] = 2.0
        assert cache.get(first.result_id) == first
        now[0] = 3.0
        third = cache.create("SELECT id + 2 AS id FROM data")
        with pytest.raises(UnknownSqlSnapshotError):
            cache.get(second.result_id)
        with pytest.raises(duckdb.CatalogException):
            connection.table(second.table_name)
        with pytest.raises(InvalidSqlError):
            cache.create("DROP TABLE data")
        assert cache.get(first.result_id) == first
        now[0] = 11.5
        assert cache.get(first.result_id) == first
        now[0] = 22.0
        with pytest.raises(UnknownSqlSnapshotError):
            cache.get(third.result_id)
        with pytest.raises(duckdb.CatalogException):
            connection.table(third.table_name)
        cache.close()


def test_snapshot_rejects_large_results_and_recovers(tmp_path: Path) -> None:
    path = tmp_path / "rows.parquet"
    writer = duckdb.connect(":memory:")
    try:
        writer.sql("SELECT range AS id FROM range(5)").write_parquet(str(path))
    finally:
        writer.close()

    with open_restricted_source_connection(path) as connection:
        connection.read_parquet(str(path)).create_view("data")
        cache = SqlSnapshotCache(connection, max_rows=3)
        with pytest.raises(SqlSnapshotTooLargeError, match="exceeds 3 rows"):
            cache.create("SELECT id FROM data")
        remaining = connection.execute(
            "SELECT table_name FROM duckdb_tables() WHERE table_name LIKE 'spv_result_%'"
        ).fetchall()
        assert remaining == []
        snapshot = cache.create("SELECT id FROM data ORDER BY id LIMIT 3")
        assert _page_ids(connection, snapshot, 0, 3) == [0, 1, 2]
        cache.close()


def test_rejected_run_keeps_existing_snapshots(tmp_path: Path) -> None:
    path = tmp_path / "rows.parquet"
    writer = duckdb.connect(":memory:")
    try:
        writer.sql("SELECT range AS id FROM range(5)").write_parquet(str(path))
    finally:
        writer.close()

    with open_restricted_source_connection(path) as connection:
        connection.read_parquet(str(path)).create_view("data")
        cache = SqlSnapshotCache(connection, max_snapshots=2, max_rows=3)
        first = cache.create("SELECT id FROM data ORDER BY id LIMIT 1")
        second = cache.create("SELECT id FROM data ORDER BY id DESC LIMIT 1")

        with pytest.raises(SqlSnapshotTooLargeError, match="exceeds 3 rows"):
            cache.create("SELECT id FROM data")

        assert cache.get(first.result_id) == first
        assert cache.get(second.result_id) == second
        assert _page_ids(connection, first, 0, 1) == [0]
        assert _page_ids(connection, second, 0, 1) == [4]
        cache.close()


def _page_ids(connection: duckdb.DuckDBPyConnection, snapshot: SqlSnapshot, start: int, end: int) -> list[int]:
    rows = connection.execute(
        f'SELECT id FROM "{snapshot.table_name}" ORDER BY "{snapshot.order_column}" LIMIT ? OFFSET ?',
        [end - start, start],
    ).fetchall()
    return [row[0] for row in rows]
