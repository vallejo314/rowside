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
from slack_parquet_viewer.data.row_display import MAX_DISPLAY_COLUMNS, RowBlockTooLargeError
from slack_parquet_viewer.domain.row_request import RowRequest, SortKey
from slack_parquet_viewer.domain.string_filter import MAX_PICKER_VALUE_CHARACTERS, ValueChoices, ValuesTooLong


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

    with open_restricted_parquet_connection(path) as connection:
        assert [column.name for column in fetch_parquet_schema(path, connection=connection).columns] == [
            "row_key",
            "category",
        ]
        assert fetch_parquet_values(path, "category", connection=connection) == ValueChoices(values=("A", "B"))

        sorts = (SortKey(column="category", direction="asc"),)
        first = fetch_parquet_rows(
            RowRequest(start_row=0, end_row=2, sorts=sorts), path, tie_break_column="row_key", connection=connection
        )
        second = fetch_parquet_rows(
            RowRequest(start_row=2, end_row=4, sorts=sorts), path, tie_break_column="row_key", connection=connection
        )
        assert [row[0] for row in first.rows + second.rows] == [1, 2, 3, 4]

        with pytest.raises(InvalidColumnError, match="Unknown tie-break column"):
            fetch_parquet_rows(RowRequest(start_row=0, end_row=1), path, tie_break_column="id", connection=connection)


def test_value_picker_never_offers_a_truncated_choice(tmp_path: Path) -> None:
    complete_path = tmp_path / "complete.parquet"
    long_path = tmp_path / "long.parquet"
    writer = duckdb.connect(":memory:")
    try:
        writer.sql(
            f"SELECT 1 AS id, repeat('x', {MAX_PICKER_VALUE_CHARACTERS}) AS label UNION ALL SELECT 2, NULL::VARCHAR"
        ).write_parquet(str(complete_path))
        writer.sql(
            f"SELECT 1 AS id, repeat('x', {MAX_PICKER_VALUE_CHARACTERS + 1}) || 'A' AS label "
            f"UNION ALL SELECT 2, repeat('x', {MAX_PICKER_VALUE_CHARACTERS + 1}) || 'B'"
        ).write_parquet(str(long_path))
    finally:
        writer.close()

    with open_restricted_parquet_connection(complete_path) as connection:
        assert fetch_parquet_values(complete_path, "label", connection=connection) == ValueChoices(
            values=("x" * MAX_PICKER_VALUE_CHARACTERS, None)
        )
    with open_restricted_parquet_connection(long_path) as connection:
        assert fetch_parquet_values(long_path, "label", connection=connection) == ValuesTooLong()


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
        assert [column.name for column in fetch_parquet_schema(allowed, connection=connection).columns] == ["id"]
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

    container_connection = open_restricted_parquet_connection(
        tmp_path / "allowed.parquet", memory_limit="512MiB", temp_limit="192MiB"
    )
    try:
        settings = container_connection.execute(
            "SELECT current_setting('memory_limit'), current_setting('max_temp_directory_size')"
        ).fetchone()
        assert settings == ("512.0 MiB", "192.0 MiB")
        with pytest.raises(duckdb.InvalidInputException):
            container_connection.execute("SET memory_limit = '1GiB'")
    finally:
        container_connection.close()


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


def test_row_preview_formats_binary_uuid_float_and_large_integer_values(tmp_path: Path) -> None:
    path = tmp_path / "special-values.parquet"
    writer = duckdb.connect(":memory:")
    try:
        writer.sql(
            """SELECT 1 AS id,
                      unhex('00FF') AS payload,
                      '550e8400-e29b-41d4-a716-446655440000'::UUID AS token,
                      'NaN'::DOUBLE AS reading,
                      9007199254740993::BIGINT AS large_id,
                      [1, 2] AS details,
                      repeat('x', 2000) || 'A' AS note
               UNION ALL
               SELECT 2, unhex('AA'), '550e8400-e29b-41d4-a716-446655440001'::UUID,
                      'Infinity'::DOUBLE, 9007199254740995::BIGINT, [3],
                      repeat('x', 2000) || 'B'
               UNION ALL
               SELECT 3, NULL::BLOB, NULL::UUID, NULL::DOUBLE, NULL::BIGINT,
                      NULL::INTEGER[], NULL::VARCHAR"""
        ).write_parquet(str(path))
    finally:
        writer.close()

    connection = open_restricted_parquet_connection(path)
    try:
        block = fetch_parquet_rows(
            RowRequest(start_row=0, end_row=3), path, tie_break_column="id", connection=connection
        )
        descending = fetch_parquet_rows(
            RowRequest(start_row=0, end_row=2, sorts=(SortKey(column="note", direction="desc"),)),
            path,
            tie_break_column="id",
            connection=connection,
        )
    finally:
        connection.close()
    assert block.rows[0][:6] == (
        1,
        "[binary: 2 bytes]",
        "550e8400-e29b-41d4-a716-446655440000",
        "NaN",
        "9007199254740993",
        "[1, 2]",
    )
    assert block.rows[1][3:5] == ("Infinity", "9007199254740995")
    assert block.rows[2][1:7] == (None, None, None, None, None, None)
    assert block.rows[0][6] == "x" * 1024 + "…"
    assert '"9007199254740993"' in block.model_dump_json()

    assert [row[0] for row in descending.rows] == [2, 1]
    assert descending.rows[0][6] == descending.rows[1][6]


def test_row_preview_rejects_schemas_too_wide_to_bound(tmp_path: Path) -> None:
    path = tmp_path / "wide.parquet"
    columns = ", ".join(f"{index} AS col_{index}" for index in range(MAX_DISPLAY_COLUMNS + 1))
    writer = duckdb.connect(":memory:")
    try:
        writer.sql(f"SELECT {columns}").write_parquet(str(path))
    finally:
        writer.close()

    with open_restricted_parquet_connection(path) as connection:
        with pytest.raises(RowBlockTooLargeError, match="at most 1024 columns"):
            fetch_parquet_rows(
                RowRequest(start_row=0, end_row=1), path, tie_break_column="col_0", connection=connection
            )
        with pytest.raises(RowBlockTooLargeError, match="at most 1024 columns"):
            fetch_parquet_schema(path, connection=connection)
