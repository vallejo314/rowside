"""Run a bounded SQL preview over one caller-trusted Parquet source."""

from pathlib import Path

import duckdb

from slack_parquet_viewer.data.row_display import (
    MAX_DISPLAY_COLUMNS,
    RowBlockTooLargeError,
    columns_for_relation,
    display_char_limit,
    display_column_sql,
    display_value,
)
from slack_parquet_viewer.domain.query_request import QueryRowRequest
from slack_parquet_viewer.domain.row_block import RowBlock


class InvalidSqlError(ValueError):
    """Report a non-SELECT statement or a query DuckDB cannot execute."""


def fetch_sql_rows(
    request: QueryRowRequest,
    path: Path,
    *,
    connection: duckdb.DuckDBPyConnection,
) -> RowBlock:
    """Return one display-bounded range from a SELECT over the source view.

    The user query determines membership and order. Page requests rerun that
    query, so a changing source could move rows between pages.

    Args:
        request: SQL and half-open row range for this preview.
        path: Caller-trusted Parquet source to expose as ``data``.
        connection: Restricted connection owned by the worker session.

    Returns:
        The query's output columns and one bounded row block.

    Raises:
        InvalidSqlError: If SQL is not one executable SELECT.
        RowBlockTooLargeError: If the output is too wide to preview.
    """
    try:
        statements = connection.extract_statements(request.sql)
        if len(statements) != 1 or statements[0].type != duckdb.StatementType.SELECT:
            raise InvalidSqlError("Run one SELECT statement at a time")
        connection.read_parquet(str(path)).create_view("data", replace=True)
        relation = connection.sql(statements[0].query)
        columns = columns_for_relation(relation)
        if len(columns) > MAX_DISPLAY_COLUMNS:
            raise RowBlockTooLargeError(f"Preview supports at most {MAX_DISPLAY_COLUMNS} columns")
        if len({column.name.casefold() for column in columns}) != len(columns):
            raise InvalidSqlError("Query result columns need unique names; add AS aliases")
        block_size = request.end_row - request.start_row
        character_limit = display_char_limit(block_size, len(columns))
        display_sql = ", ".join(display_column_sql(column, character_limit, alias=None) for column in columns)
        rows = relation.project(display_sql).limit(block_size + 1, request.start_row).fetchall()
    except duckdb.Error as error:
        raise InvalidSqlError(str(error)[:1024]) from error

    return RowBlock(
        columns=columns,
        rows=tuple(tuple(display_value(value) for value in row) for row in rows[:block_size]),
        start_row=request.start_row,
        end_of_result=len(rows) <= block_size,
    )
