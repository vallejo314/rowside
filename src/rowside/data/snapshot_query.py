"""Snapshot paging, value-picker, and export queries over materialized DuckDB results.

Provides `fetch_snapshot_rows`, `fetch_snapshot_json_rows`,
`fetch_snapshot_export` (plus format helpers `fetch_snapshot_csv`,
`fetch_snapshot_parquet`, `fetch_snapshot_xlsx`), and `fetch_snapshot_values`
so grid navigation and exports reuse a stored `SqlSnapshot` without rerunning
the user's `SELECT`.
"""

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
    """Fetch one display-bounded table page from `snapshot` with active sorts and filters.

    Runs on the `connection` that owns the snapshot result table. Bounds
    variable-width cells inside DuckDB using `display_char_limit` and fetches
    one extra row to set `end_of_result` accurately.

    Raises:
        InvalidSqlError: If a sort or filter column is invalid or DuckDB fails.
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
    """Fetch one untruncated JSON page from `snapshot` in the same order as the table view.

    Runs on the `connection` that owns the snapshot result table. Serializes
    each row via DuckDB `to_json(struct_pack(...))`, quotes non-finite numeric
    tokens, and formats records within `MAX_BLOCK_RESPONSE_BYTES`, checking both
    per-record formatting and the final serialized `SnapshotJsonPage`.

    Raises:
        InvalidSqlError: If a sort or filter column is invalid or DuckDB fails.
        RowBlockTooLargeError: If the formatted records or serialized page
            exceed `MAX_BLOCK_RESPONSE_BYTES`.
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
    """Export all filtered, sorted rows from `snapshot` in the requested `format`.

    CSV ignores `output_path` and streams in memory. Parquet uses `output_path`
    as a temporary scratch file (unlinked on exit); XLSX uses
    `output_path.with_suffix(".xlsx")` with the default temp directory for XML
    scratch files. All formats return the exported bytes in
    `SnapshotExportResult` and propagate format-specific export and SQL errors.

    Raises:
        ValueError: If `format` is `"parquet"` or `"xlsx"` and `output_path` is `None`.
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
    """Export all filtered, sorted rows from `snapshot` as bounded, spreadsheet-safe CSV.

    Cell text is not display-truncated. Keeps `BLOB`, `BOOLEAN`, and scalar
    numeric columns uncast while casting other types to `VARCHAR` in DuckDB,
    then streams rows in batches of 200 through `write_csv`. Raises
    `InvalidSqlError` on invalid columns or DuckDB errors, and
    `RowBlockTooLargeError` if output exceeds `max_bytes`.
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
    """Export all filtered, sorted rows from `snapshot` as Parquet via DuckDB `COPY`.

    Preserves native DuckDB column types. `output_path` must be permitted by
    `connection`; any prior file at `output_path` is removed before writing and
    the temporary file is always unlinked in `finally`. Raises
    `RowBlockTooLargeError` if the written file exceeds `max_bytes` or DuckDB
    raises `duckdb.IOException`, and `InvalidSqlError` on invalid columns or
    other DuckDB errors.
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
    """Export all filtered, sorted rows from `snapshot` as a native Excel table.

    Keeps `BOOLEAN` and scalar numeric columns native and casts other types
    (including temporal, `BLOB`, and compound values) to `VARCHAR` in DuckDB so
    timezone, sub-millisecond, interval, and out-of-range date details survive
    before `write_xlsx` decides native Excel cells.

    Preflights cell count, cell length, and UTF-8 bytes in DuckDB with
    `validate_xlsx_size`, then streams rows one at a time into `write_xlsx`
    (using `output_path` as a temporary ZIP file, unlinked on exit, and
    `temp_directory` for XML scratch files when set). Raises `InvalidSqlError`
    on invalid columns or DuckDB errors, and `ExcelExportError` on Excel limits,
    disallowed header/encoding characters, or resource caps.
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
    """List distinct string values from a `VARCHAR` column across the full `snapshot`.

    Runs on the `connection` that owns the snapshot result table. Values are
    ordered `ASC NULLS LAST` without applying active grid filters. Fetches at
    most `MAX_DISTINCT_VALUES + 1` distinct prefixes of up to
    `MAX_PICKER_VALUE_CHARACTERS + 1` characters (counting `NULL` toward
    `MAX_DISTINCT_VALUES`) so oversized columns are rejected before loading
    unbounded text. Checks `TooManyValues` before `ValuesTooLong` and returns
    `ValueChoices` when distinct values fit both caps.

    Raises:
        InvalidSqlError: If `column` is missing, not `VARCHAR`, or DuckDB fails.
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
    """Keep `BOOLEAN` and scalar numeric columns native; cast all other types to `VARCHAR`."""
    reference = column_sql(column.name, alias="result")
    if column.data_type == "BOOLEAN" or is_numeric_type(column.data_type):
        return reference
    return f"CAST({reference} AS VARCHAR) AS {quoted_identifier(column.name)}"


def _csv_rows(
    query: str, parameters: list[object], *, connection: duckdb.DuckDBPyConnection
) -> Iterator[tuple[object, ...]]:
    """Execute `query` and stream rows in batches of 200."""
    cursor = connection.execute(query, parameters)
    while rows := cursor.fetchmany(200):
        yield from rows


def _xlsx_rows(connection: duckdb.DuckDBPyConnection) -> Iterator[tuple[object, ...]]:
    """Yield one row at a time from the active cursor on `connection`."""
    while (row := connection.fetchone()) is not None:
        yield row


def _fetch_page(
    request: RowRequest, snapshot: SqlSnapshot, projection: str, *, connection: duckdb.DuckDBPyConnection
) -> list[tuple[object, ...]]:
    """Run a filtered, ordered snapshot page query and fetch `block_size + 1` rows.

    The extra row lets callers detect `end_of_result` without a separate count
    query. `projection` must be built from trusted snapshot columns referencing
    the `result` alias.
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
