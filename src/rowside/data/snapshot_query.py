"""Page and export one materialized SQL result without rerunning its SELECT."""

from collections.abc import Iterator
from pathlib import Path
from typing import assert_never, cast

import duckdb

from rowside.data.csv_output import write_csv
from rowside.data.json_output import format_json_record, quote_nonfinite_json_tokens
from rowside.data.row_display import display_char_limit, display_column_sql, display_value
from rowside.data.snapshot_sql import ordered_snapshot_query
from rowside.data.snapshot_xlsx import validate_xlsx_size
from rowside.data.sql_identifiers import column_sql, quoted_identifier
from rowside.data.sql_snapshot import SqlSnapshot
from rowside.data.sql_types import is_numeric_type
from rowside.data.xlsx_export import write_xlsx
from rowside.domain.export import ExportFormat
from rowside.domain.query_errors import InvalidSqlError, RowBlockTooLargeError
from rowside.domain.query_session import (
    SnapshotExportRequest,
    SnapshotExportResult,
    SnapshotJsonPage,
)
from rowside.domain.row_block import MAX_BLOCK_RESPONSE_BYTES, RowBlock
from rowside.domain.row_request import RowRequest
from rowside.domain.schema import Column
from rowside.domain.string_filter import (
    MAX_DISTINCT_VALUES,
    MAX_PICKER_VALUE_CHARACTERS,
    TooManyValues,
    ValueChoices,
    ValueOptionsResult,
    ValuesTooLong,
)


def fetch_snapshot_rows(
    request: RowRequest, snapshot: SqlSnapshot, *, connection: duckdb.DuckDBPyConnection
) -> RowBlock:
    """Apply grid filters and sorts to a frozen result before paging.

    Args:
        request: Bounded row range and current grid state.
        snapshot: Worker-local result created by a previous Run.
        connection: Connection that owns the temporary result table.

    Returns:
        Ordered user columns and one display-bounded row block.

    Raises:
        InvalidSqlError: If a requested sort or filter column is invalid.
    """
    columns = snapshot.columns
    block_size = request.end_row - request.start_row
    character_limit = display_char_limit(block_size, len(columns))
    display_sql = ", ".join(display_column_sql(column, character_limit, alias="result") for column in columns)
    rows = _fetch_page(request, snapshot, display_sql, connection=connection)
    return RowBlock(
        columns=columns,
        rows=tuple(tuple(display_value(value) for value in row) for row in rows[:block_size]),
        start_row=request.start_row,
        end_of_result=len(rows) <= block_size,
    )


def fetch_snapshot_json_rows(
    request: RowRequest, snapshot: SqlSnapshot, *, connection: duckdb.DuckDBPyConnection
) -> SnapshotJsonPage:
    """Format one stored result page as JSON without truncating its cells.

    Args:
        request: Bounded row range and the same grid state used by the table.
        snapshot: Worker-local result created by a previous Run.
        connection: Connection that owns the temporary result table.

    Returns:
        JSON row objects in the same order as the table page.

    Raises:
        InvalidSqlError: If a sort or filter column is invalid.
        RowBlockTooLargeError: If the serialized page exceeds the response limit.
    """
    fields = ", ".join(
        f"{quoted_identifier(column.name)} := {column_sql(column.name, alias='result')}" for column in snapshot.columns
    )
    rows = _fetch_page(request, snapshot, f"to_json(struct_pack({fields}))", connection=connection)
    block_size = request.end_row - request.start_row
    records: list[str] = []
    remaining = MAX_BLOCK_RESPONSE_BYTES
    for row in rows[:block_size]:
        record = format_json_record(quote_nonfinite_json_tokens(cast(str, row[0])), max_bytes=remaining)
        records.append(record)
        remaining -= len(record.encode("utf-8"))
    page = SnapshotJsonPage(
        records=tuple(records),
        start_row=request.start_row,
        end_of_result=len(rows) <= block_size,
    )
    if len(page.model_dump_json().encode("utf-8")) > MAX_BLOCK_RESPONSE_BYTES:
        raise RowBlockTooLargeError("JSON page exceeds the response limit")
    return page


def fetch_snapshot_export(
    format: ExportFormat,
    request: SnapshotExportRequest,
    snapshot: SqlSnapshot,
    *,
    connection: duckdb.DuckDBPyConnection,
    max_bytes: int,
    output_path: Path | None = None,
) -> SnapshotExportResult:
    """Export using the caller's byte budget and scratch path when needed.

    CSV needs no path. Parquet writes to output_path; XLSX replaces its suffix with .xlsx.

    Raises:
        ValueError: If Parquet or XLSX has no output path.
    """
    if format == "csv":
        return fetch_snapshot_csv(request, snapshot, connection=connection, max_bytes=max_bytes)
    if output_path is None:
        raise ValueError("Export path is required for file-backed formats")
    if format == "parquet":
        return fetch_snapshot_parquet(
            request, snapshot, connection=connection, output_path=output_path, max_bytes=max_bytes
        )
    if format == "xlsx":
        return fetch_snapshot_xlsx(
            request, snapshot, connection=connection, output_path=output_path.with_suffix(".xlsx"), max_bytes=max_bytes
        )
    assert_never(format)


def fetch_snapshot_csv(
    request: SnapshotExportRequest, snapshot: SqlSnapshot, *, connection: duckdb.DuckDBPyConnection, max_bytes: int
) -> SnapshotExportResult:
    """Export all rows from the stored SQL result with the grid's sorts and filters.

    Cell text is not display-truncated. Formula-like text gains a leading tab
    so spreadsheet apps treat it as text. Exports over the byte limit raise
    an error instead of returning a partial file.
    """
    projection = ", ".join(
        column_sql(column.name, alias="result") if column.data_type == "BLOB" else _export_column_sql(column)
        for column in snapshot.columns
    )
    query, parameters = ordered_snapshot_query(request.sorts, request.filters, snapshot, projection)
    try:
        content = write_csv(
            snapshot.columns,
            _csv_rows(query, parameters, connection=connection),
            max_bytes=max_bytes,
        )
    except duckdb.Error as error:
        raise InvalidSqlError(str(error)[:1024]) from error
    return SnapshotExportResult.from_bytes(content)


def fetch_snapshot_parquet(
    request: SnapshotExportRequest,
    snapshot: SqlSnapshot,
    *,
    connection: duckdb.DuckDBPyConnection,
    output_path: Path,
    max_bytes: int,
) -> SnapshotExportResult:
    """Export the full, typed result in the grid's order and filter state.

    DuckDB writes only to a caller-allowed path. The function checks the
    temporary file's size, reads it for transport, then removes it.
    """
    projection = ", ".join(column_sql(column.name, alias="result") for column in snapshot.columns)
    query, parameters = ordered_snapshot_query(request.sorts, request.filters, snapshot, projection)
    target = "'" + str(output_path).replace("'", "''") + "'"
    output_path.unlink(missing_ok=True)
    try:
        connection.execute(f"COPY ({query}) TO {target} (FORMAT PARQUET)", parameters)
        if output_path.stat().st_size > max_bytes:
            raise RowBlockTooLargeError("Parquet export exceeds the configured size limit")
        return SnapshotExportResult.from_bytes(output_path.read_bytes())
    except duckdb.IOException as error:
        raise RowBlockTooLargeError("Parquet export could not fit within the configured size limit") from error
    except duckdb.Error as error:
        raise InvalidSqlError(str(error)[:1024]) from error
    finally:
        output_path.unlink(missing_ok=True)


def fetch_snapshot_xlsx(
    request: SnapshotExportRequest,
    snapshot: SqlSnapshot,
    *,
    connection: duckdb.DuckDBPyConnection,
    output_path: Path,
    max_bytes: int,
    temp_directory: Path | None = None,
) -> SnapshotExportResult:
    """Export the complete ordered result as a typed Excel table.

    Check cell count and text sizes in DuckDB before fetching values into Python.
    Convert temporal and unsupported values to text in DuckDB before deciding
    whether Excel can store them natively. This preserves timezone, nanosecond,
    interval, and out-of-range date details.
    """
    projection = ", ".join(_export_column_sql(column) for column in snapshot.columns)
    query, parameters = ordered_snapshot_query(request.sorts, request.filters, snapshot, projection)
    try:
        validate_xlsx_size(query, parameters, snapshot.columns, connection=connection)
        connection.execute(query, parameters)
        content = write_xlsx(
            snapshot.columns,
            _xlsx_rows(connection),
            output_path=output_path,
            max_bytes=max_bytes,
            temp_directory=temp_directory,
        )
    except duckdb.Error as error:
        raise InvalidSqlError(str(error)[:1024]) from error
    return SnapshotExportResult.from_bytes(content)


def fetch_snapshot_values(
    column: str, snapshot: SqlSnapshot, *, connection: duckdb.DuckDBPyConnection
) -> ValueOptionsResult:
    """List complete string choices from a frozen SQL result.

    Args:
        column: String result column selected by the filter picker.
        snapshot: Worker-local result created by a previous Run.
        connection: Connection that owns the temporary result table.

    Returns:
        Picker choices or a signal to use the text filter.

    Raises:
        InvalidSqlError: If the requested column is absent or non-string.
    """
    if not any(item.name == column and item.data_type == "VARCHAR" for item in snapshot.columns):
        raise InvalidSqlError(f"Unknown or non-string query result column: {column}")
    expression = column_sql(column, alias="result")
    try:
        rows = connection.execute(
            f"SELECT DISTINCT left({expression}, ?) AS value "
            f"FROM {quoted_identifier(snapshot.table_name)} AS result "
            "ORDER BY value ASC NULLS LAST LIMIT ?",
            [MAX_PICKER_VALUE_CHARACTERS + 1, MAX_DISTINCT_VALUES + 1],
        ).fetchall()
    except duckdb.Error as error:
        raise InvalidSqlError(str(error)[:1024]) from error
    if len(rows) > MAX_DISTINCT_VALUES:
        return TooManyValues()
    if any(value is not None and len(value) > MAX_PICKER_VALUE_CHARACTERS for (value,) in rows):
        return ValuesTooLong()
    return ValueChoices(values=tuple(row[0] for row in rows))


def _export_column_sql(column: Column) -> str:
    """Keep native numeric types and preserve other values as DuckDB text."""
    reference = column_sql(column.name, alias="result")
    if column.data_type == "BOOLEAN" or is_numeric_type(column.data_type):
        return reference
    return f"CAST({reference} AS VARCHAR) AS {quoted_identifier(column.name)}"


def _csv_rows(
    query: str, parameters: list[object], *, connection: duckdb.DuckDBPyConnection
) -> Iterator[tuple[object, ...]]:
    """Run the query after the CSV header fits, then fetch rows in batches of 200."""
    cursor = connection.execute(query, parameters)
    while rows := cursor.fetchmany(200):
        yield from rows


def _xlsx_rows(connection: duckdb.DuckDBPyConnection) -> Iterator[tuple[object, ...]]:
    """Fetch one preflight-bounded row at a time for the workbook writer."""
    while (row := connection.fetchone()) is not None:
        yield row


def _fetch_page(
    request: RowRequest, snapshot: SqlSnapshot, projection: str, *, connection: duckdb.DuckDBPyConnection
) -> list[tuple[object, ...]]:
    """Apply one checked grid state to either result projection.

    The caller builds the projection from trusted result columns. Filter values
    remain bound parameters.

    Args:
        request: Bounded row range and current grid state.
        snapshot: Stored result whose columns validate sorts and filters.
        projection: SQL expression for display cells or JSON row objects.
        connection: Connection that owns the stored result.

    Returns:
        Projected rows plus one extra row for the end-of-result check.

    Raises:
        InvalidSqlError: If a column is invalid or DuckDB rejects the page.
    """
    query, parameters = ordered_snapshot_query(request.sorts, request.filters, snapshot, projection)
    block_size = request.end_row - request.start_row
    try:
        return connection.execute(
            f"{query} LIMIT ? OFFSET ?",
            [*parameters, block_size + 1, request.start_row],
        ).fetchall()
    except duckdb.Error as error:
        raise InvalidSqlError(str(error)[:1024]) from error
