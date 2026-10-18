"""Bound Bolt's process-local SQLite OAuth state records."""

import asyncio
from threading import Lock
from time import time

from slack_sdk.oauth.state_store.sqlite3 import SQLite3OAuthStateStore

DEFAULT_MAX_PENDING_OAUTH_STATES = 1024


class OAuthStateCapacityError(RuntimeError):
    """Report that another OAuth state would exceed the pending-state cap."""


class BoundedSQLiteOAuthStateStore(SQLite3OAuthStateStore):
    """Prune expired states and cap new state issuance within one process.

    Multiple processes need a shared store with an atomic admission limit.
    """

    def __init__(self, *, database: str, expiration_seconds: int, max_pending: int) -> None:
        """Configure Bolt's SQLite state store with a positive pending cap."""
        if max_pending < 1:
            raise ValueError("Pending OAuth state cap must be positive")
        super().__init__(database=database, expiration_seconds=expiration_seconds)
        self._max_pending = max_pending
        self._admission_lock = Lock()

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
