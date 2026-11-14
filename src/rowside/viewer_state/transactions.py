"""Keep metadata transaction completion and rollback consistent."""

from collections.abc import Iterator
from contextlib import contextmanager

import duckdb


@contextmanager
def metadata_transaction(connection: duckdb.DuckDBPyConnection) -> Iterator[None]:
    """Commit metadata writes or roll back a body or commit failure.

    The caller owns the connection and its lock.
    """
    connection.execute("BEGIN")
    try:
        yield
        connection.execute("COMMIT")
    except BaseException:
        connection.execute("ROLLBACK")
        raise
