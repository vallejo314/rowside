"""Read trusted Parquet data for the grid through DuckDB."""

import math
from datetime import date, datetime, time
from decimal import Decimal
from pathlib import Path
from uuid import UUID

import duckdb

from slack_parquet_viewer.domain.query_result import CellValue
from slack_parquet_viewer.domain.row_block import MAX_BLOCK_RESPONSE_BYTES, RowBlock
from slack_parquet_viewer.domain.row_request import RowRequest, SortKey
from slack_parquet_viewer.domain.schema import Column, ResultSchema
from slack_parquet_viewer.domain.string_filter import (
    MAX_DISTINCT_VALUES,
    MAX_PICKER_VALUE_CHARACTERS,
    StringFilter,
    TextFilter,
    TooManyValues,
    ValueChoices,
    ValueOptionsResult,
    ValuesTooLong,
)

MAX_DISPLAY_COLUMNS = 1024
MAX_DISPLAY_CHARACTERS = 1024
MAX_SAFE_JSON_INTEGER = (1 << 53) - 1  # Largest integer JavaScript Number can represent exactly.
_NATIVE_SCALAR_TYPES = frozenset(
    {
        "BOOLEAN",
        "TINYINT",
        "SMALLINT",
        "INTEGER",
        "BIGINT",
        "HUGEINT",
        "UTINYINT",
        "USMALLINT",
        "UINTEGER",
        "UBIGINT",
        "UHUGEINT",
        "FLOAT",
        "DOUBLE",
        "DATE",
        "UUID",
    }
)


class InvalidColumnError(ValueError):
    """Report a requested column absent from or incompatible with the result."""


class RowBlockTooLargeError(ValueError):
    """Report a schema too wide to materialize as one bounded row block."""


def fetch_parquet_rows(
    request: RowRequest,
    path: Path,
    *,
    tie_break_column: str,
    connection: duckdb.DuckDBPyConnection | None = None,
) -> RowBlock:
    """Filter and sort a Parquet result before fetching a row block.

    Args:
        request: Dataset-independent range, sort, and string filters.
        path: Trusted Parquet file to query.
        tie_break_column: Column the caller knows to be unique; stabilizes tied sorts.
        connection: Existing connection to reuse without closing it.

    Returns:
        Ordered columns, display rows, and an end-of-result marker.

    Raises:
        InvalidColumnError: If a requested or tie-break column is absent or incompatible.
        RowBlockTooLargeError: If the result has too many columns for a bounded preview.
    """
    owns_connection = connection is None
    if connection is None:
        connection = duckdb.connect(":memory:")
    try:
        relation = connection.read_parquet(str(path))
        columns = _columns(relation)
        if len(columns) > MAX_DISPLAY_COLUMNS:
            raise RowBlockTooLargeError(f"Preview supports at most {MAX_DISPLAY_COLUMNS} columns")
        column_types = {column.name: column.data_type for column in columns}
        if tie_break_column not in column_types:
            raise InvalidColumnError(f"Unknown tie-break column: {tie_break_column}")
        block_size = request.end_row - request.start_row
        display_limit = _display_char_limit(block_size, len(columns))
        display_sql = ", ".join(_display_column_sql(column, display_limit) for column in columns)
        order_sql = _order_sql(request.sorts, column_types, tie_break_column)
        where_sql, filter_parameters = _filter_sql(request.filters, column_types)
        rows = connection.execute(
            f"""SELECT {display_sql}
                FROM read_parquet(?) AS data
                WHERE {where_sql}
                ORDER BY {order_sql}
                LIMIT ? OFFSET ?""",
            [str(path), *filter_parameters, block_size + 1, request.start_row],
        ).fetchall()
    finally:
        if owns_connection:
            connection.close()

    return RowBlock(
        columns=columns,
        rows=tuple(tuple(_display_value(value) for value in row) for row in rows[:block_size]),
        start_row=request.start_row,
        end_of_result=len(rows) <= block_size,
    )


def fetch_parquet_schema(path: Path, *, connection: duckdb.DuckDBPyConnection | None = None) -> ResultSchema:
    """Read ordered column names and types from a Parquet file.

    Args:
        path: Trusted Parquet file to inspect.
        connection: Existing connection to reuse without closing it.

    Returns:
        The file's ordered columns and DuckDB types.

    Raises:
        RowBlockTooLargeError: If the schema exceeds the preview column limit.
    """
    owns_connection = connection is None
    if connection is None:
        connection = duckdb.connect(":memory:")
    try:
        columns = _columns(connection.read_parquet(str(path)))
        if len(columns) > MAX_DISPLAY_COLUMNS:
            raise RowBlockTooLargeError(f"Preview supports at most {MAX_DISPLAY_COLUMNS} columns")
        return ResultSchema(columns=columns)
    finally:
        if owns_connection:
            connection.close()


def fetch_parquet_values(
    path: Path,
    column: str,
    *,
    connection: duckdb.DuckDBPyConnection | None = None,
) -> ValueOptionsResult:
    """Return complete string choices when the picker limits allow them.

    The query compares prefixes one character past the picker limit. A prefix
    that long signals a value the picker cannot list in full.

    Args:
        path: Trusted Parquet file to inspect.
        column: Name of a string column in that file.
        connection: Existing connection to reuse without closing it.

    Returns:
        Complete choices, or a reason to use the text filter.

    Raises:
        InvalidColumnError: If the requested column is absent or non-string.
    """
    owns_connection = connection is None
    if connection is None:
        connection = duckdb.connect(":memory:")
    try:
        columns = _columns(connection.read_parquet(str(path)))
        if not any(item.name == column and item.data_type == "VARCHAR" for item in columns):
            raise InvalidColumnError(f"Unknown or non-string filter column: {column}")
        rows = connection.execute(
            f"""SELECT DISTINCT left({_column_sql(column)}, ?) AS value
                FROM read_parquet(?) AS data
                ORDER BY value ASC NULLS LAST
                LIMIT ?""",
            [MAX_PICKER_VALUE_CHARACTERS + 1, str(path), MAX_DISTINCT_VALUES + 1],
        ).fetchall()
    finally:
        if owns_connection:
            connection.close()

    if len(rows) > MAX_DISTINCT_VALUES:
        return TooManyValues()
    if any(value is not None and len(value) > MAX_PICKER_VALUE_CHARACTERS for (value,) in rows):
        return ValuesTooLong()
    return ValueChoices(values=tuple(row[0] for row in rows))


def _order_sql(sorts: tuple[SortKey, ...], column_types: dict[str, str], tie_break_column: str) -> str:
    """Preserve sort priority and append the caller's tie-break column.

    Args:
        sorts: Validated sort choices in their requested order.
        column_types: Types from the opened result schema.
        tie_break_column: Unique column supplied by the caller.

    Returns:
        Safe SQL order expressions for the complete result.

    Raises:
        InvalidColumnError: If a sort column is absent from the result.
    """
    expressions: list[str] = []
    for sort in sorts:
        if sort.column not in column_types:
            raise InvalidColumnError(f"Unknown sort column: {sort.column}")
        expressions.append(f"{_column_sql(sort.column)} {sort.direction.upper()} NULLS LAST")
    if not any(sort.column == tie_break_column for sort in sorts):
        expressions.append(f"{_column_sql(tie_break_column)} ASC")
    return ", ".join(expressions)


def _columns(relation: duckdb.DuckDBPyRelation) -> tuple[Column, ...]:
    """Pair relation column names and types in order."""
    return tuple(
        Column(name=name, data_type=str(data_type))
        for name, data_type in zip(relation.columns, relation.types, strict=True)
    )


def _filter_sql(filters: dict[str, StringFilter], column_types: dict[str, str]) -> tuple[str, list[object]]:
    """Build predicates from validated columns while binding every filter value.

    Args:
        filters: Active text or selected-value filters keyed by column name.
        column_types: Types from the opened result schema.

    Returns:
        The combined SQL predicate and its positional parameter values.
    """
    predicates: list[str] = []
    parameters: list[object] = []
    for column, model in filters.items():
        if column_types.get(column) != "VARCHAR":
            raise InvalidColumnError(f"Unknown or non-string filter column: {column}")
        expression = _column_sql(column)
        if isinstance(model, TextFilter):
            predicate = (
                f"contains(lower({expression}), lower(?))"
                if model.operator == "contains"
                else f"lower({expression}) = lower(?)"
            )
            predicates.append(predicate)
            parameters.append(model.value)
            continue

        selected = [value for value in model.values if value is not None]
        choices: list[str] = []
        if selected:
            placeholders = ", ".join("?" for _ in selected)
            choices.append(f"{expression} IN ({placeholders})")
            parameters.extend(selected)
        if None in model.values:
            choices.append(f"{expression} IS NULL")
        predicates.append(f"({' OR '.join(choices)})" if choices else "FALSE")
    return " AND ".join(predicates) if predicates else "TRUE", parameters


def _column_sql(name: str) -> str:
    """Quote a column name that has already been checked against the schema."""
    return f"data.{_quoted_identifier(name)}"


def _quoted_identifier(name: str) -> str:
    """Escape one DuckDB identifier without changing its spelling."""
    escaped = name.replace('"', '""')
    return f'"{escaped}"'


def _display_char_limit(block_size: int, column_count: int) -> int:
    """Reserve room for JSON escaping across the requested block."""
    # Allow eight serialized bytes per character, including escaping and row separators.
    return min(MAX_DISPLAY_CHARACTERS, max(1, MAX_BLOCK_RESPONSE_BYTES // (8 * block_size * max(1, column_count))))


def _display_column_sql(column: Column, character_limit: int) -> str:
    """Bound variable-width cells before DuckDB passes them to Python."""
    reference = _column_sql(column.name)
    if column.data_type == "BLOB":
        value_sql = f"'[binary: ' || octet_length({reference})::VARCHAR || ' bytes]'"
    elif column.data_type in _NATIVE_SCALAR_TYPES or column.data_type.startswith(("DECIMAL(", "TIMESTAMP", "TIME")):
        value_sql = reference
    else:
        text_sql = f"CAST({reference} AS VARCHAR)"
        value_sql = (
            f"CASE WHEN length({text_sql}) > {character_limit} "
            f"THEN left({text_sql}, {character_limit}) || '…' ELSE {text_sql} END"
        )
    return f"{value_sql} AS {_quoted_identifier(column.name)}"


def _display_value(value: object) -> CellValue:
    """Format typed cells only after DuckDB has filtered, sorted, and sliced them."""
    if value is None or isinstance(value, (str, bool)):
        return value
    if isinstance(value, int):
        return str(value) if abs(value) > MAX_SAFE_JSON_INTEGER else value
    if isinstance(value, float):
        if math.isnan(value):
            return "NaN"
        if math.isinf(value):
            return "Infinity" if value > 0 else "-Infinity"
        return value
    if isinstance(value, bytes):
        return f"[binary: {len(value)} bytes]"
    if isinstance(value, UUID):
        return str(value)
    if isinstance(value, Decimal):
        return str(value)
    if isinstance(value, datetime):
        return value.isoformat(sep=" ")
    if isinstance(value, (date, time)):
        return value.isoformat()
    raise TypeError(f"Unsupported cell type: {type(value).__name__}")
