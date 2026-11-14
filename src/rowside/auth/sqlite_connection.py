"""Close OAuth operation connections after SQLite finishes their transaction."""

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
