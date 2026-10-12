"""Page and filter one materialized SQL result without rerunning its SELECT."""

import duckdb

from slack_parquet_viewer.data.row_display import (
    column_sql,
    display_char_limit,
    display_column_sql,
    display_value,
    quoted_identifier,
)
from slack_parquet_viewer.data.sql_query import InvalidSqlError
from slack_parquet_viewer.data.sql_snapshot import SqlSnapshot
from slack_parquet_viewer.data.string_filter_sql import InvalidColumnError, string_filter_sql
from slack_parquet_viewer.domain.row_block import RowBlock
from slack_parquet_viewer.domain.row_request import RowRequest
from slack_parquet_viewer.domain.string_filter import (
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
    names = {column.name for column in columns}
    if any(sort.column not in names for sort in request.sorts):
        raise InvalidSqlError("Unknown query result sort column")
    try:
        predicate, parameters = string_filter_sql(
            request.filters, {column.name: column.data_type for column in columns}, alias="result"
        )
    except InvalidColumnError as error:
        raise InvalidSqlError(str(error)) from error
    block_size = request.end_row - request.start_row
    character_limit = display_char_limit(block_size, len(columns))
    display_sql = ", ".join(display_column_sql(column, character_limit, alias="result") for column in columns)
    order_clauses = [
        f"{column_sql(sort.column, alias='result')} {sort.direction.upper()} NULLS LAST" for sort in request.sorts
    ]
    order_clauses.append(f"{column_sql(snapshot.order_column, alias='result')} ASC")
    order_sql = ", ".join(order_clauses)
    try:
        rows = connection.execute(
            f"SELECT {display_sql} FROM {quoted_identifier(snapshot.table_name)} AS result "
            f"WHERE {predicate} ORDER BY {order_sql} LIMIT ? OFFSET ?",
            [*parameters, block_size + 1, request.start_row],
        ).fetchall()
    except duckdb.Error as error:
        raise InvalidSqlError(str(error)[:1024]) from error
    return RowBlock(
        columns=columns,
        rows=tuple(tuple(display_value(value) for value in row) for row in rows[:block_size]),
        start_row=request.start_row,
        end_of_result=len(rows) <= block_size,
    )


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
