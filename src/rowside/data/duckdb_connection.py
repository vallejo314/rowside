"""Restricted in-memory DuckDB connection factory (`open_restricted_source_connection`).

Configures per-worker thread, memory, spill-directory, and path allowlist limits,
disables external access and automatic extension loading, and locks DuckDB
configuration before returning the connection.
"""

from pathlib import Path

import duckdb

WORKER_THREADS = 2
WORKER_MEMORY_LIMIT = "1GiB"
WORKER_TEMP_LIMIT = "1GiB"


def open_restricted_source_connection(
    path: Path,
    *,
    temp_directory: Path | None = None,
    export_path: Path | None = None,
    memory_limit: str = WORKER_MEMORY_LIMIT,
    temp_limit: str = WORKER_TEMP_LIMIT,
) -> duckdb.DuckDBPyConnection:
    """Open an in-memory DuckDB connection locked to one source file and resource budget.

    Resolves `path` (and `export_path`, when given) into `allowed_paths`, caps
    threads at `WORKER_THREADS` (2), disables external access and extension
    auto-install/autoload, and sets `lock_configuration = true` so later SQL
    cannot loosen those limits. Closes the connection if any setup step fails.
    The caller owns closing the returned connection and cleaning up
    `temp_directory` or `export_path`.

    Args:
        path: Caller-trusted source file path to allow.
        temp_directory: Optional private directory for DuckDB spill files.
        export_path: Optional private path for a temporary Parquet export.
        memory_limit: DuckDB memory ceiling (set below the container cap when containerized).
        temp_limit: DuckDB size ceiling for the spill directory (such as `"1GiB"`).

    Returns:
        A locked in-memory connection ready for worker queries.
    """
    connection = duckdb.connect(":memory:")
    try:
        allowed_paths = [str(path.resolve())]
        if export_path is not None:
            allowed_paths.append(str(export_path.resolve()))
        connection.execute("SET allowed_paths = ?", [allowed_paths])
        connection.execute("SET threads = ?", [WORKER_THREADS])
        connection.execute("SET memory_limit = ?", [memory_limit])
        connection.execute("SET max_temp_directory_size = ?", [temp_limit])
        if temp_directory is not None:
            connection.execute("SET temp_directory = ?", [str(temp_directory.resolve())])
        connection.execute("SET enable_external_access = false")
        connection.execute("SET autoinstall_known_extensions = false")
        connection.execute("SET autoload_known_extensions = false")
        connection.execute("SET lock_configuration = true")
    except Exception:
        connection.close()
        raise
    return connection
