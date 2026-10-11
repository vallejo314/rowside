"""Check Parquet queries independently of the example API."""

from pathlib import Path

import duckdb
import pytest

from slack_parquet_viewer.data.duckdb_connection import open_restricted_parquet_connection
from slack_parquet_viewer.data.parquet_query import (
    InvalidColumnError,
    fetch_parquet_rows,
    fetch_parquet_schema,
    fetch_parquet_values,
)
from slack_parquet_viewer.domain.row_request import RowRequest, SortKey
from slack_parquet_viewer.domain.string_filter import ValueChoices


def test_parquet_queries_accept_a_caller_chosen_tie_break_column(tmp_path: Path) -> None:
    """Keep adjacent row blocks stable without requiring an id column."""
    path = tmp_path / "other.parquet"
    connection = duckdb.connect(":memory:")
    try:
        connection.sql(
            "SELECT * FROM (VALUES (3, 'A'), (1, 'A'), (4, 'B'), (2, 'A')) AS rows(row_key, category)"
        ).write_parquet(str(path))
    finally:
        connection.close()

    assert [column.name for column in fetch_parquet_schema(path).columns] == ["row_key", "category"]
    assert fetch_parquet_values(path, "category") == ValueChoices(values=("A", "B"))

    sorts = (SortKey(column="category", direction="asc"),)
    first = fetch_parquet_rows(RowRequest(start_row=0, end_row=2, sorts=sorts), path, tie_break_column="row_key")
    second = fetch_parquet_rows(RowRequest(start_row=2, end_row=4, sorts=sorts), path, tie_break_column="row_key")
    assert [row[0] for row in first.rows + second.rows] == [1, 2, 3, 4]

    with pytest.raises(InvalidColumnError, match="Unknown tie-break column"):
        fetch_parquet_rows(RowRequest(start_row=0, end_row=1), path, tie_break_column="id")


def test_restricted_connection_reads_only_its_selected_file(tmp_path: Path) -> None:
    allowed = tmp_path / "allowed.parquet"
    denied = tmp_path / "denied.parquet"
    writer = duckdb.connect(":memory:")
    try:
        writer.sql("SELECT 1 AS id").write_parquet(str(allowed))
        writer.sql("SELECT 2 AS id").write_parquet(str(denied))
    finally:
        writer.close()

    connection = open_restricted_parquet_connection(allowed)
    try:
        block = fetch_parquet_rows(
            RowRequest(start_row=0, end_row=1), allowed, tie_break_column="id", connection=connection
        )
        assert block.rows == ((1,),)
        with pytest.raises(duckdb.PermissionException):
            connection.execute("SELECT * FROM read_parquet(?)", [str(denied)])
        with pytest.raises(duckdb.InvalidInputException):
            connection.execute("SET allowed_paths = ?", [[str(denied)]])
    finally:
        connection.close()


def test_restricted_connection_locks_resource_limits(tmp_path: Path) -> None:
    connection = open_restricted_parquet_connection(tmp_path / "allowed.parquet")
    try:
        settings = connection.execute(
            """SELECT current_setting('threads'),
                      current_setting('memory_limit'),
                      current_setting('max_temp_directory_size')"""
        ).fetchone()
        assert settings == (2, "1.0 GiB", "1.0 GiB")
        with pytest.raises(duckdb.InvalidInputException):
            connection.execute("SET memory_limit = '2GiB'")
    finally:
        connection.close()


def test_restricted_connection_uses_private_spill_directory(tmp_path: Path) -> None:
    spill_directory = tmp_path / "scratch" / "duckdb-spill"
    connection = open_restricted_parquet_connection(tmp_path / "allowed.parquet", temp_directory=spill_directory)
    try:
        setting = connection.execute("SELECT current_setting('temp_directory')").fetchone()
        assert setting == (str(spill_directory.resolve()),)
        with pytest.raises(duckdb.InvalidInputException):
            connection.execute("SET temp_directory = 'other'")
    finally:
        connection.close()
