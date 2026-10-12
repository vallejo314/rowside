"""Run a bounded SQL preview over one caller-trusted Parquet source."""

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
    quoted_identifier,
)
from slack_parquet_viewer.data.string_filter_sql import InvalidColumnError, string_filter_sql
from slack_parquet_viewer.domain.query_request import QueryRowRequest, QueryValuesRequest
from slack_parquet_viewer.domain.row_block import RowBlock
from slack_parquet_viewer.domain.schema import Column
from slack_parquet_viewer.domain.string_filter import (
    MAX_DISTINCT_VALUES,
    MAX_PICKER_VALUE_CHARACTERS,
    TooManyValues,
    ValueChoices,
    ValueOptionsResult,
    ValuesTooLong,
)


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
        relation = query_relation(request.sql, path, connection)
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


def fetch_sql_values(
    request: QueryValuesRequest,
    path: Path,
    *,
    connection: duckdb.DuckDBPyConnection,
) -> ValueOptionsResult:
    """Return complete string choices from the user's logical SQL result.

    Args:
        request: SQL and result column whose values the picker should list.
        path: Caller-trusted Parquet source to expose as ``data``.
        connection: Restricted connection owned by the worker session.

    Returns:
        Choices or a signal that the picker should use text search.

    Raises:
        InvalidSqlError: If SQL is invalid or the result column is not a string.
    """
    try:
        relation = query_relation(request.sql, path, connection)
        columns = columns_for_relation(relation)
        if len({column.name.casefold() for column in columns}) != len(columns):
            raise InvalidSqlError("Query result columns need unique names; add AS aliases")
        if not any(column.name == request.column and column.data_type == "VARCHAR" for column in columns):
            raise InvalidSqlError(f"Unknown or non-string query result column: {request.column}")
        value_sql = column_sql(request.column, alias="result")
        rows = connection.execute(
            f"""SELECT DISTINCT left({value_sql}, ?) AS value
                FROM ({relation.sql_query()}) AS result
                ORDER BY value ASC NULLS LAST
                LIMIT ?""",
            [MAX_PICKER_VALUE_CHARACTERS + 1, MAX_DISTINCT_VALUES + 1],
        ).fetchall()
    except duckdb.Error as error:
        raise InvalidSqlError(str(error)[:1024]) from error

    if len(rows) > MAX_DISTINCT_VALUES:
        return TooManyValues()
    if any(value is not None and len(value) > MAX_PICKER_VALUE_CHARACTERS for (value,) in rows):
        return ValuesTooLong()
    return ValueChoices(values=tuple(row[0] for row in rows))


def query_relation(sql: str, path: Path, connection: duckdb.DuckDBPyConnection) -> duckdb.DuckDBPyRelation:
    """Bind the source file as ``data`` and return a relation for one SELECT.

    Args:
        sql: User query to validate and bind to the source view.
        path: Caller-trusted Parquet source exposed as ``data``.
        connection: Restricted worker connection.

    Returns:
        A lazy relation for the validated SELECT.

    Raises:
        InvalidSqlError: If the input is not exactly one SELECT statement.
    """
    statements = connection.extract_statements(sql)
    if len(statements) != 1 or statements[0].type != duckdb.StatementType.SELECT:
        raise InvalidSqlError("Run one SELECT statement at a time")
    connection.read_parquet(str(path)).create_view("data", replace=True)
    return connection.sql(statements[0].query)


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
