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
    quoted_identifier,
)
from slack_parquet_viewer.data.string_filter_sql import InvalidColumnError, string_filter_sql
from slack_parquet_viewer.domain.query_request import QueryRowRequest
from slack_parquet_viewer.domain.row_block import RowBlock
from slack_parquet_viewer.domain.schema import Column


class InvalidSqlError(ValueError):
    """Report a non-SELECT statement or a query DuckDB cannot execute."""


def fetch_sql_rows(
    request: QueryRowRequest,
    path: Path,
    *,
    connection: duckdb.DuckDBPyConnection,
) -> RowBlock:
    """Return one display-bounded range from a SELECT over the source view.

    The user query determines initial membership. Grid filters and sorts apply
    to that complete result before paging. Page requests rerun the query, so
    a changing source could move rows.

    Args:
        request: SQL, half-open row range, and optional grid filters and sorts.
        path: Caller-trusted Parquet source to expose as ``data``.
        connection: Restricted connection owned by the worker session.

    Returns:
        The query's output columns and one bounded row block.

    Raises:
        InvalidSqlError: If SQL is invalid or a requested output column is incompatible.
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
        if request.filters:
            try:
                predicate, parameters = string_filter_sql(
                    request.filters, {column.name: column.data_type for column in columns}, alias="result"
                )
            except InvalidColumnError as error:
                raise InvalidSqlError(str(error)) from error
            relation = connection.sql(
                f"SELECT * FROM ({relation.sql_query()}) AS result WHERE {predicate}", params=parameters
            )
        if request.sorts:
            relation = relation.order(_sort_sql(request, columns))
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


def _sort_sql(request: QueryRowRequest, columns: tuple[Column, ...]) -> str:
    """Order the complete SQL result, using other output columns to break ties."""
    names = {column.name for column in columns}
    selected = {sort.column for sort in request.sorts}
    if not selected <= names:
        raise InvalidSqlError("Unknown query result sort column")
    clauses = [f"{quoted_identifier(sort.column)} {sort.direction.upper()} NULLS LAST" for sort in request.sorts]
    clauses.extend(
        f"{quoted_identifier(column.name)} ASC NULLS LAST" for column in columns if column.name not in selected
    )
    return ", ".join(clauses)
