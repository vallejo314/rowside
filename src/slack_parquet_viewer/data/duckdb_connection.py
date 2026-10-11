"""Configure DuckDB access to one trusted Parquet file."""

from pathlib import Path

import duckdb


def open_restricted_parquet_connection(path: Path) -> duckdb.DuckDBPyConnection:
    """Disable external access except for the selected Parquet path.

    Args:
        path: Caller-trusted file path to allow.

    Returns:
        A connection with its configuration locked after the file allowlist is set.
    """
    connection = duckdb.connect(":memory:")
    try:
        connection.execute("SET allowed_paths = ?", [[str(path.resolve())]])
        connection.execute("SET enable_external_access = false")
        connection.execute("SET lock_configuration = true")
    except Exception:
        connection.close()
        raise
    return connection
