"""Run Bolt installation-store operations outside the HTTP event loop."""

import asyncio
import sqlite3
from collections.abc import Callable
from functools import partial
from threading import Lock

from slack_sdk.oauth.installation_store import Bot, Installation
from slack_sdk.oauth.installation_store.sqlite3 import SQLite3InstallationStore

from rowside.auth.sqlite_connection import ClosingSQLiteConnection


class AsyncSQLiteInstallationStore(SQLite3InstallationStore):
    """Offload complete SQLite operations and serialize the SDK's lazy initialization."""

    def __init__(self, *, database: str, client_id: str) -> None:
        """Keep one operation lock for this process-local store."""
        super().__init__(database=database, client_id=client_id)
        self._operation_lock = Lock()

    def connect(self) -> sqlite3.Connection:
        """Return an operation connection that closes after its transaction context."""
        if not self.init_called:
            self.init()  # type: ignore[no-untyped-call]
        return sqlite3.connect(database=self.database, factory=ClosingSQLiteConnection)

    async def async_save(self, installation: Installation) -> None:
        """Persist the user and any bot grant without blocking other HTTP requests."""
        await asyncio.to_thread(self._run, partial(self.save, installation))

    async def async_save_bot(self, bot: Bot) -> None:
        """Persist a bot grant outside the event loop."""
        await asyncio.to_thread(self._run, partial(self.save_bot, bot))

    async def async_find_installation(
        self,
        *,
        enterprise_id: str | None,
        team_id: str | None,
        user_id: str | None = None,
        is_enterprise_install: bool | None = False,
    ) -> Installation | None:
        """Look up a user grant outside the event loop."""
        return await asyncio.to_thread(
            self._run,
            partial(
                self.find_installation,
                enterprise_id=enterprise_id,
                team_id=team_id,
                user_id=user_id,
                is_enterprise_install=is_enterprise_install,
            ),
        )

    async def async_find_bot(
        self, *, enterprise_id: str | None, team_id: str | None, is_enterprise_install: bool | None = False
    ) -> Bot | None:
        """Look up a bot grant outside the event loop."""
        return await asyncio.to_thread(
            self._run,
            partial(
                self.find_bot,
                enterprise_id=enterprise_id,
                team_id=team_id,
                is_enterprise_install=is_enterprise_install,
            ),
        )

    def _run[Result](self, operation: Callable[[], Result]) -> Result:
        """Run initialization and each operation together under the store lock."""
        with self._operation_lock:
            return operation()
