"""Check Parquet queries independently of the example API."""

from pathlib import Path

import duckdb
import pytest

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
