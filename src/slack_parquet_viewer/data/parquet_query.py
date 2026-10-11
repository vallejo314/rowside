"""Read trusted Parquet data for the grid through DuckDB."""

from pathlib import Path

import duckdb

from slack_parquet_viewer.data.row_display import (
    MAX_DISPLAY_COLUMNS,
    RowBlockTooLargeError,
    column_sql,
    columns_for_relation,
    display_char_limit,
    display_column_sql,
    display_value,
)
from slack_parquet_viewer.domain.row_block import RowBlock
from slack_parquet_viewer.domain.row_request import RowRequest, SortKey
from slack_parquet_viewer.domain.schema import ResultSchema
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
        RowBlockTooLargeError: If the result has too many columns for a bounded preview.
    """
    owns_connection = connection is None
    if connection is None:
        connection = duckdb.connect(":memory:")
    try:
        relation = connection.read_parquet(str(path))
        columns = columns_for_relation(relation)
        if len(columns) > MAX_DISPLAY_COLUMNS:
            raise RowBlockTooLargeError(f"Preview supports at most {MAX_DISPLAY_COLUMNS} columns")
        column_types = {column.name: column.data_type for column in columns}
        if tie_break_column not in column_types:
            raise InvalidColumnError(f"Unknown tie-break column: {tie_break_column}")
        block_size = request.end_row - request.start_row
        display_limit = display_char_limit(block_size, len(columns))
        display_sql = ", ".join(display_column_sql(column, display_limit) for column in columns)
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
        rows=tuple(tuple(display_value(value) for value in row) for row in rows[:block_size]),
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
        columns = columns_for_relation(connection.read_parquet(str(path)))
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
        columns = columns_for_relation(connection.read_parquet(str(path)))
        if not any(item.name == column and item.data_type == "VARCHAR" for item in columns):
            raise InvalidColumnError(f"Unknown or non-string filter column: {column}")
        rows = connection.execute(
            f"""SELECT DISTINCT left({column_sql(column)}, ?) AS value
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
        expressions.append(f"{column_sql(sort.column)} {sort.direction.upper()} NULLS LAST")
    if not any(sort.column == tie_break_column for sort in sorts):
        expressions.append(f"{column_sql(tie_break_column)} ASC")
    return ", ".join(expressions)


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
        expression = column_sql(column)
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
