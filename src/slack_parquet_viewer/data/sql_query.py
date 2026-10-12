"""Validate a SELECT against one caller-trusted Parquet source."""

from pathlib import Path

import duckdb


class InvalidSqlError(ValueError):
    """Report a non-SELECT statement or a query DuckDB cannot execute."""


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
