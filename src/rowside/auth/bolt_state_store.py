"""Bounded process-local SQLite OAuth state store for Slack Bolt.

`BoundedSQLiteOAuthStateStore` prunes expired states, caps pending
authorizations at `DEFAULT_MAX_PENDING_OAUTH_STATES` (1024, raising
`OAuthStateCapacityError` when full), serializes issuance and consumption, and
strips state tokens from Slack SDK log lines.
"""

import asyncio
import logging
import sqlite3
from threading import Lock
from time import time

from slack_sdk.oauth.state_store.sqlite3 import SQLite3OAuthStateStore

from rowside.auth.sqlite_connection import ClosingSQLiteConnection

DEFAULT_MAX_PENDING_OAUTH_STATES = 1024
_STATE_LOG_MESSAGES = {
    "issue's insertion result:": "Slack OAuth state issued",
    "consume's query result:": "Slack OAuth state lookup completed",
    "Failed to find any persistent data for state:": "Slack OAuth state lookup failed",
}


class _OAuthStateLogFilter(logging.Filter):
    """Retain SDK state-store diagnostics without their state values or storage details."""

    def filter(self, record: logging.LogRecord) -> bool:
        """Replace the SDK messages that embed OAuth state."""
        message = record.getMessage()
        for prefix, replacement in _STATE_LOG_MESSAGES.items():
            if message.startswith(prefix):
                record.msg = replacement
                record.args = ()
                break
        return True


class OAuthStateCapacityError(RuntimeError):
    """Report that another OAuth state would exceed the pending-state cap."""


class BoundedSQLiteOAuthStateStore(SQLite3OAuthStateStore):
    """Prune expired OAuth states and cap pending issuance within one process.

    Rejects `max_pending < 1` (`ValueError`) and uses `ClosingSQLiteConnection`
    for every `self.connect()` operation. Serializes `issue` and `consume`
    behind one lock so concurrent callbacks cannot double-consume a state;
    `async_issue` and `async_consume` offload both methods via
    `asyncio.to_thread`. Multiple API processes require a shared store with
    atomic admission limits.
    """

    def __init__(self, *, database: str, expiration_seconds: int, max_pending: int) -> None:
        """Configure Bolt's SQLite state store with a positive pending cap."""
        if max_pending < 1:
            raise ValueError("Pending OAuth state cap must be positive")
        logger = logging.getLogger(__name__)
        if not any(isinstance(filter_, _OAuthStateLogFilter) for filter_ in logger.filters):
            logger.addFilter(_OAuthStateLogFilter())
        super().__init__(database=database, expiration_seconds=expiration_seconds, logger=logger)
        self._max_pending = max_pending
        self._admission_lock = Lock()

    def connect(self) -> sqlite3.Connection:
        """Return an operation connection that closes after its transaction context."""
        if not self.init_called:
            self.init()  # type: ignore[no-untyped-call]
        return sqlite3.connect(database=self.database, factory=ClosingSQLiteConnection)

    async def async_issue(self) -> str:
        """Run state admission and SQLite work outside the event loop."""
        return await asyncio.to_thread(self.issue)

    async def async_consume(self, state: str) -> bool:
        """Consume state outside the event loop without permitting concurrent reuse."""
        return await asyncio.to_thread(self.consume, state)

    def issue(self) -> str:
        """Remove expired rows before asking Bolt's store to issue a state.

        Raises:
            OAuthStateCapacityError: If all pending slots remain in use.
        """
        with self._admission_lock:
            with self.connect() as connection:
                connection.execute("DELETE FROM oauth_states WHERE expire_at <= ?", (time(),))
                count = connection.execute("SELECT COUNT(*) FROM oauth_states").fetchone()
            if count is not None and count[0] >= self._max_pending:
                raise OAuthStateCapacityError("Too many pending Slack authorizations")
            return super().issue()

    def consume(self, state: str) -> bool:
        """Serialize the SDK's read-then-delete with issuance and other consumers."""
        with self._admission_lock:
            return super().consume(state)
