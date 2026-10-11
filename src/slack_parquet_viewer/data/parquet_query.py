"""Read trusted Parquet data for the grid through DuckDB."""

from datetime import date, datetime, time
from decimal import Decimal
from pathlib import Path

import duckdb

from slack_parquet_viewer.domain.query_result import CellValue
from slack_parquet_viewer.domain.row_block import RowBlock
from slack_parquet_viewer.domain.row_request import RowRequest, SortKey
from slack_parquet_viewer.domain.schema import Column, ResultSchema
from slack_parquet_viewer.domain.string_filter import (
    MAX_DISTINCT_VALUES,
    StringFilter,
    TextFilter,
    TooManyValues,
    ValueChoices,
    ValueOptionsResult,
)


class InvalidColumnError(ValueError):
    """Report a requested column absent from or incompatible with the result."""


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
    """
    owns_connection = connection is None
    if connection is None:
        connection = duckdb.connect(":memory:")
    try:
        relation = connection.read_parquet(str(path))
        columns = _columns(relation)
        column_types = {column.name: column.data_type for column in columns}
        if tie_break_column not in column_types:
            raise InvalidColumnError(f"Unknown tie-break column: {tie_break_column}")
        block_size = request.end_row - request.start_row
        order_sql = _order_sql(request.sorts, column_types, tie_break_column)
        where_sql, filter_parameters = _filter_sql(request.filters, column_types)
        rows = connection.execute(
            f"""SELECT *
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


def fetch_parquet_schema(path: Path) -> ResultSchema:
    """Read ordered column names and types from a Parquet file.

    Args:
        path: Trusted Parquet file to inspect.

    Returns:
        The file's ordered columns and DuckDB types.
    """
    connection = duckdb.connect(":memory:")
    try:
        return ResultSchema(columns=_columns(connection.read_parquet(str(path))))
    finally:
        connection.close()


def fetch_parquet_values(path: Path, column: str) -> ValueOptionsResult:
    """List a string column's distinct values up to the picker cap.

    Args:
        path: Trusted Parquet file to inspect.
        column: Name of a string column in that file.

    Returns:
        Ordered choices, or a signal that there are too many to list.

    Raises:
        InvalidColumnError: If the requested column is absent or non-string.
    """
    connection = duckdb.connect(":memory:")
    try:
        columns = _columns(connection.read_parquet(str(path)))
        if not any(item.name == column and item.data_type == "VARCHAR" for item in columns):
            raise InvalidColumnError(f"Unknown or non-string filter column: {column}")
        rows = connection.execute(
            f"""SELECT DISTINCT {_column_sql(column)} AS value
                FROM read_parquet(?) AS data
                ORDER BY value ASC NULLS LAST
                LIMIT ?""",
            [str(path), MAX_DISTINCT_VALUES + 1],
        ).fetchall()
    finally:
        connection.close()

    if len(rows) > MAX_DISTINCT_VALUES:
        return TooManyValues()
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
    escaped = name.replace('"', '""')
    return f'data."{escaped}"'


def _display_value(value: object) -> CellValue:
    """Format typed cells only after DuckDB has filtered, sorted, and sliced them."""
    if value is None or isinstance(value, (str, int, float, bool)):
        return value
    if isinstance(value, Decimal):
        return str(value)
    if isinstance(value, datetime):
        return value.isoformat(sep=" ")
    if isinstance(value, (date, time)):
        return value.isoformat()
    raise TypeError(f"Unsupported cell type: {type(value).__name__}")
