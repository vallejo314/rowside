"""Configure DuckDB access to one trusted source file."""

from pathlib import Path

import duckdb

WORKER_THREADS = 2
WORKER_MEMORY_LIMIT = "1GiB"
WORKER_TEMP_LIMIT = "1GiB"


def open_restricted_source_connection(
    path: Path,
    *,
    temp_directory: Path | None = None,
    memory_limit: str = WORKER_MEMORY_LIMIT,
    temp_limit: str = WORKER_TEMP_LIMIT,
) -> duckdb.DuckDBPyConnection:
    """Set file and DuckDB resource limits before locking the connection.

    Args:
        path: Caller-trusted source file path to allow.
        temp_directory: Optional private directory for DuckDB spill files; the caller owns cleanup.
        memory_limit: DuckDB allocation ceiling, below the container cap when containerized.
        temp_limit: Maximum bytes DuckDB may write to its spill directory.

    Returns:
        A connection with its configuration locked after the file allowlist is set.
    """
    connection = duckdb.connect(":memory:")
    try:
        connection.execute("SET allowed_paths = ?", [[str(path.resolve())]])
        connection.execute("SET threads = ?", [WORKER_THREADS])
        connection.execute("SET memory_limit = ?", [memory_limit])
        connection.execute("SET max_temp_directory_size = ?", [temp_limit])
        if temp_directory is not None:
            connection.execute("SET temp_directory = ?", [str(temp_directory.resolve())])
        connection.execute("SET enable_external_access = false")
        connection.execute("SET lock_configuration = true")
    except Exception:
        connection.close()
        raise
    return connection
