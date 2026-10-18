"""Page and export one materialized SQL result without rerunning its SELECT."""

import csv
import re
from collections.abc import Iterator
from pathlib import Path
from typing import cast

import duckdb

from slack_parquet_viewer.data.json_output import format_json_record
from slack_parquet_viewer.data.row_display import display_char_limit, display_column_sql, display_value
from slack_parquet_viewer.data.sql_identifiers import column_sql, quoted_identifier
from slack_parquet_viewer.data.sql_snapshot import SqlSnapshot
from slack_parquet_viewer.data.sql_types import is_numeric_type
from slack_parquet_viewer.data.string_filter_sql import InvalidColumnError, string_filter_sql
from slack_parquet_viewer.data.xlsx_export import write_xlsx
from slack_parquet_viewer.domain.excel_export import (
    MAX_EXCEL_CELL_CHARACTERS,
    MAX_EXCEL_CELLS,
    MAX_EXCEL_CONTENT_BYTES,
    ExcelExportError,
    ExcelExportReason,
)
from slack_parquet_viewer.domain.query_errors import InvalidSqlError, RowBlockTooLargeError
from slack_parquet_viewer.domain.query_session import (
    SnapshotExportRequest,
    SnapshotExportResult,
    SnapshotJsonPage,
)
from slack_parquet_viewer.domain.row_block import MAX_BLOCK_RESPONSE_BYTES, RowBlock
from slack_parquet_viewer.domain.row_request import RowRequest, SortKey
from slack_parquet_viewer.domain.schema import Column
from slack_parquet_viewer.domain.string_filter import (
    MAX_DISTINCT_VALUES,
    MAX_PICKER_VALUE_CHARACTERS,
    StringFilter,
    TooManyValues,
    ValueChoices,
    ValueOptionsResult,
    ValuesTooLong,
)

_JSON_STRING_OR_NONFINITE = re.compile(
    r"""
    (?P<string> "(?:\\.|[^"\\])*" )
    |
    (?P<token> (?<=[\s:,\[]) -?(?:nan|inf(?:inity)?) (?=[\s,\]}]) )
    """,
    re.VERBOSE | re.IGNORECASE,
)
"""Match complete JSON strings or bare nonfinite values between JSON separators.

The string branch consumes escaped quotes and backslashes first, keeping token-like
text inside strings untouched.
"""

_FORMULA_PREFIXES = ("=", "+", "-", "@", "＝", "＋", "－", "＠")
_IGNORED_FORMULA_LEADING = " \t\r\n\v\f\u00a0\ufeff\x00"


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
        record = format_json_record(_quote_nonfinite_json_tokens(cast(str, row[0])), max_bytes=remaining)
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
    query, parameters = _ordered_result_query(request.sorts, request.filters, snapshot, projection)
    output = _BoundedCsv(max_bytes)
    writer = csv.writer(output, quoting=csv.QUOTE_ALL)
    writer.writerow(_spreadsheet_safe_csv_field(column.name) for column in snapshot.columns)
    try:
        cursor = connection.execute(query, parameters)
        while rows := cursor.fetchmany(200):
            writer.writerows(tuple(_spreadsheet_safe_csv_field(value) for value in row) for row in rows)
    except duckdb.Error as error:
        raise InvalidSqlError(str(error)[:1024]) from error
    return SnapshotExportResult.from_bytes(output.content().encode("utf-8"))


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
    query, parameters = _ordered_result_query(request.sorts, request.filters, snapshot, projection)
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
    query, parameters = _ordered_result_query(request.sorts, request.filters, snapshot, projection)
    try:
        _validate_xlsx_size(query, parameters, snapshot.columns, connection=connection)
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


def _validate_xlsx_size(
    query: str,
    parameters: list[object],
    columns: tuple[Column, ...],
    *,
    connection: duckdb.DuckDBPyConnection,
) -> None:
    """Reject oversized cell content before Python or the workbook buffers it."""
    text = [f"CAST({column_sql(column.name, alias='checked')} AS VARCHAR)" for column in columns]
    byte_lengths = ", ".join(f"octet_length(encode({expression}))" for expression in text)
    character_lengths = ", ".join(f"length({expression})" for expression in text)
    size = connection.execute(
        f"SELECT count(*), coalesce(sum(list_sum([{byte_lengths}])), 0), "
        f"coalesce(max(list_max([{character_lengths}])), 0) FROM ({query}) AS checked",
        parameters,
    ).fetchone()
    assert size is not None
    if (size[0] + 1) * len(columns) > MAX_EXCEL_CELLS:
        raise ExcelExportError(ExcelExportReason.CELL_COUNT)
    if size[2] > MAX_EXCEL_CELL_CHARACTERS:
        raise ExcelExportError(ExcelExportReason.CELL_LENGTH)
    header_bytes = sum(len(column.name.encode("utf-8")) for column in columns)
    if size[1] + header_bytes > MAX_EXCEL_CONTENT_BYTES:
        raise ExcelExportError(ExcelExportReason.CONTENT_SIZE)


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
    query, parameters = _ordered_result_query(request.sorts, request.filters, snapshot, projection)
    block_size = request.end_row - request.start_row
    try:
        return connection.execute(
            f"{query} LIMIT ? OFFSET ?",
            [*parameters, block_size + 1, request.start_row],
        ).fetchall()
    except duckdb.Error as error:
        raise InvalidSqlError(str(error)[:1024]) from error


def _ordered_result_query(
    sorts: tuple[SortKey, ...],
    filters: dict[str, StringFilter],
    snapshot: SqlSnapshot,
    projection: str,
) -> tuple[str, list[object]]:
    """Build the filtered, sorted query used by pages and full exports."""
    names = {column.name for column in snapshot.columns}
    if any(sort.column not in names for sort in sorts):
        raise InvalidSqlError("Unknown query result sort column")
    try:
        predicate, parameters = string_filter_sql(
            filters, {column.name: column.data_type for column in snapshot.columns}, alias="result"
        )
    except InvalidColumnError as error:
        raise InvalidSqlError(str(error)) from error
    order_clauses = [f"{column_sql(sort.column, alias='result')} {sort.direction.upper()} NULLS LAST" for sort in sorts]
    order_clauses.append(f"{column_sql(snapshot.order_column, alias='result')} ASC")
    order_sql = ", ".join(order_clauses)
    return (
        f"SELECT {projection} FROM {quoted_identifier(snapshot.table_name)} AS result "
        f"WHERE {predicate} ORDER BY {order_sql}",
        list(parameters),
    )


def _spreadsheet_safe_csv_field(value: object) -> object:
    """Keep text that looks like a formula from executing in spreadsheets."""
    if not isinstance(value, str):
        return value
    if value.lstrip(_IGNORED_FORMULA_LEADING).startswith(_FORMULA_PREFIXES):
        return "\t" + value
    return value


class _BoundedCsv:
    """Collect CSV chunks up to the UTF-8 byte limit."""

    def __init__(self, max_bytes: int) -> None:
        self._parts: list[str] = []
        self._size = 0
        self._max_bytes = max_bytes

    def write(self, value: str) -> int:
        """Add a CSV chunk, raising an error if it exceeds the byte limit."""
        size = len(value.encode("utf-8"))
        if self._size + size > self._max_bytes:
            raise RowBlockTooLargeError("CSV export exceeds the configured size limit")
        self._parts.append(value)
        self._size += size
        return len(value)

    def content(self) -> str:
        """Join the CSV chunks after the query finishes."""
        return "".join(self._parts)


def _quote_nonfinite_json_tokens(record: str) -> str:
    """Quote bare nonfinite values while leaving JSON strings and numbers intact."""
    return _JSON_STRING_OR_NONFINITE.sub(lambda match: match.group("string") or f'"{match.group("token")}"', record)
