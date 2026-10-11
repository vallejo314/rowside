"""Configure DuckDB access to one trusted Parquet file."""

from pathlib import Path

import duckdb

WORKER_THREADS = 2
WORKER_MEMORY_LIMIT = "1GiB"
WORKER_TEMP_LIMIT = "1GiB"


def open_restricted_parquet_connection(path: Path) -> duckdb.DuckDBPyConnection:
    """Set file and DuckDB resource limits before locking the connection.

    Args:
        path: Caller-trusted file path to allow.

    Returns:
        A connection with its configuration locked after the file allowlist is set.
    """
    connection = duckdb.connect(":memory:")
    try:
        connection.execute("SET allowed_paths = ?", [[str(path.resolve())]])
        connection.execute("SET threads = ?", [WORKER_THREADS])
        connection.execute("SET memory_limit = ?", [WORKER_MEMORY_LIMIT])
        connection.execute("SET max_temp_directory_size = ?", [WORKER_TEMP_LIMIT])
        connection.execute("SET enable_external_access = false")
        connection.execute("SET lock_configuration = true")
    except Exception:
        connection.close()
        raise
    return connection
