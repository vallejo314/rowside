"""Validate a SELECT against the assigned file's data view."""

import duckdb


class InvalidSqlError(ValueError):
    """Report a non-SELECT statement or a query DuckDB cannot execute."""


def query_relation(sql: str, connection: duckdb.DuckDBPyConnection) -> duckdb.DuckDBPyRelation:
    """Return a relation for one SELECT against the bound ``data`` view.

    Args:
        sql: User query to validate and bind to the source view.
        connection: Restricted worker connection.

    Returns:
        A lazy relation for the validated SELECT.

    Raises:
        InvalidSqlError: If the input is not exactly one SELECT statement.
    """
    statements = connection.extract_statements(sql)
    if len(statements) != 1 or statements[0].type != duckdb.StatementType.SELECT:
        raise InvalidSqlError("Run one SELECT statement at a time")
    return connection.sql(statements[0].query)
