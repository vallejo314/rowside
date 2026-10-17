"""Exercise stable paging, grid state, and choices over cached SQL results."""

from pathlib import Path

import pytest

from slack_parquet_viewer.data.duckdb_connection import open_restricted_source_connection
from slack_parquet_viewer.data.snapshot_query import fetch_snapshot_rows, fetch_snapshot_values
from slack_parquet_viewer.data.sql_query import InvalidSqlError
from slack_parquet_viewer.data.sql_snapshot import SqlSnapshotCache
from slack_parquet_viewer.demo.fixture import write_example_parquet
from slack_parquet_viewer.domain.row_request import RowRequest, SortKey
from slack_parquet_viewer.domain.string_filter import ValueChoices, ValuesFilter


def test_volatile_query_pages_one_frozen_result(tmp_path: Path) -> None:
    path = write_example_parquet(tmp_path / "orders.parquet")
    with open_restricted_source_connection(path) as connection:
        connection.read_parquet(str(path)).create_view("data")
        cache = SqlSnapshotCache(connection)
        snapshot = cache.create("SELECT id FROM data ORDER BY random()")
        first_request = RowRequest(start_row=0, end_row=50)
        first = fetch_snapshot_rows(first_request, snapshot, connection=connection)
        second = fetch_snapshot_rows(RowRequest(start_row=50, end_row=100), snapshot, connection=connection)
        assert first.rows == fetch_snapshot_rows(first_request, snapshot, connection=connection).rows
        assert len({row[0] for row in first.rows + second.rows}) == 100
        assert second.start_row == 50
        cache.close()


def test_grid_sorts_and_filters_apply_to_the_frozen_result(tmp_path: Path) -> None:
    path = write_example_parquet(tmp_path / "orders.parquet")
    with open_restricted_source_connection(path) as connection:
        connection.read_parquet(str(path)).create_view("data")
        cache = SqlSnapshotCache(connection)
        snapshot = cache.create("SELECT id, status FROM data ORDER BY id LIMIT 10")
        request = RowRequest(
            start_row=0,
            end_row=2,
            sorts=(SortKey(column="id", direction="desc"),),
            filters={"status": ValuesFilter(kind="values", values=("active",))},
        )
        first = fetch_snapshot_rows(request, snapshot, connection=connection)
        second = fetch_snapshot_rows(
            RowRequest(start_row=2, end_row=4, sorts=request.sorts, filters=request.filters),
            snapshot,
            connection=connection,
        )
        assert [row[0] for row in first.rows + second.rows] == [10, 7, 4, 1]
        assert second.end_of_result is True
        with pytest.raises(InvalidSqlError, match="sort column"):
            fetch_snapshot_rows(
                RowRequest(start_row=0, end_row=1, sorts=(SortKey(column="missing", direction="asc"),)),
                snapshot,
                connection=connection,
            )
        cache.close()


def test_picker_choices_come_from_one_limited_result(tmp_path: Path) -> None:
    path = write_example_parquet(tmp_path / "orders.parquet")
    with open_restricted_source_connection(path) as connection:
        connection.read_parquet(str(path)).create_view("data")
        cache = SqlSnapshotCache(connection)
        snapshot = cache.create('SELECT status AS "State Label" FROM data ORDER BY id LIMIT 4')
        assert fetch_snapshot_values("State Label", snapshot, connection=connection) == ValueChoices(
            values=("active", "complete", "pending")
        )
        with pytest.raises(InvalidSqlError, match="non-string"):
            other = cache.create("SELECT id FROM data LIMIT 1")
            fetch_snapshot_values("id", other, connection=connection)
        cache.close()
