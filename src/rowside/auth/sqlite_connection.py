"""Auto-closing `sqlite3.Connection` subclass (`ClosingSQLiteConnection`) for OAuth stores.

Python's default `sqlite3.Connection.__exit__` commits or rolls back a
transaction without closing the connection; `ClosingSQLiteConnection` closes it
in `finally` so per-operation SQLite connections don't leak file descriptors.
"""

from sqlite3 import Connection
from types import TracebackType
from typing import Literal


class ClosingSQLiteConnection(Connection):
    """Keep SQLite's commit/rollback behavior and close on context exit."""

    def __exit__(
        self,
        exc_type: type[BaseException] | None,
        exc_value: BaseException | None,
        traceback: TracebackType | None,
    ) -> Literal[False]:
        """Close after transaction completion, including when completion raises."""
        try:
            return super().__exit__(exc_type, exc_value, traceback)
        finally:
            self.close()
