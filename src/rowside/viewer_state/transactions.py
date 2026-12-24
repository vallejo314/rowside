"""DuckDB transaction context manager (`metadata_transaction`) for viewer state.

`viewer_state.schema` and `viewer_state.store` use it so multi-statement
updates roll back on any error, including `BaseException`.
"""

from collections.abc import Iterator
from contextlib import contextmanager

import duckdb


@contextmanager
def metadata_transaction(connection: duckdb.DuckDBPyConnection) -> Iterator[None]:
    """Run a block inside a DuckDB transaction, rolling back on any error.

    Runs `BEGIN` on entry and `COMMIT` on normal exit. Any `BaseException`
    (including `KeyboardInterrupt` or a failed `COMMIT`) triggers `ROLLBACK`
    before re-raising. The caller owns `connection` and its lock.
    """
    connection.execute("BEGIN")
    try:
        yield
        connection.execute("COMMIT")
    except BaseException:
        connection.execute("ROLLBACK")
        raise
