"""Single-statement `SELECT` validator (`query_relation`) for DuckDB source queries.

Parses user SQL through DuckDB before binding it as a lazy relation, rejecting
multi-statement or non-`SELECT` input.
"""

import duckdb

from rowside.domain.query_errors import InvalidSqlError as InvalidSqlError


def query_relation(sql: str, connection: duckdb.DuckDBPyConnection) -> duckdb.DuckDBPyRelation:
    """Validate that `sql` contains exactly one `SELECT` statement and bind it on `connection`.

    Uses `connection.extract_statements` so comments and string literals do not
    confuse statement splitting, then returns the lazy relation for the bound
    query (typically referencing the connection's `data` view).

    Raises:
        InvalidSqlError: If `sql` is empty, has multiple statements, or is not a `SELECT`.
        duckdb.Error: If DuckDB fails to parse or bind the statement.
    """
    statements = connection.extract_statements(sql)
    if len(statements) != 1 or statements[0].type != duckdb.StatementType.SELECT:
        raise InvalidSqlError("Run one SELECT statement at a time")
    return connection.sql(statements[0].query)
