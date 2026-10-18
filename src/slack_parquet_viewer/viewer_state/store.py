"""Serialize metadata access through one API-owned DuckDB connection."""

from functools import partial
from pathlib import Path
from threading import Lock
from uuid import uuid4

import duckdb
from starlette.concurrency import run_in_threadpool

from slack_parquet_viewer.domain.saved_view import (
    DeleteViewRequest,
    Preferences,
    PreferenceUpdate,
    SavedView,
    SavedViewDefinition,
    SaveViewRequest,
    ViewerStoredState,
)
from slack_parquet_viewer.domain.viewer_scope import ViewerScope

MAX_SAVED_VIEWS = 50


class StateConflict(ValueError):
    """Report an update based on an obsolete stored revision."""


class StateNotFound(ValueError):
    """Hide records outside the current identity and file scope."""


class StateCapacityError(ValueError):
    """Limit the number of definitions stored for one user and file."""


class ViewerStateStore:
    """Own one writable connection and run serialized calls off the event loop."""

    def __init__(self, directory: Path) -> None:
        """Retain the storage directory without opening it before first use."""
        self._directory = directory
        self._lock = Lock()
        self._connection: duckdb.DuckDBPyConnection | None = None

    async def load(self, scope: ViewerScope) -> ViewerStoredState:
        """Read personal preferences and views for the current file."""
        return await run_in_threadpool(partial(self._load, scope))

    async def save_view(self, scope: ViewerScope, request: SaveViewRequest) -> SavedView:
        """Create or conditionally replace a private view."""
        if request.definition.source.file_id != scope.file_id:
            raise ValueError("A saved view must refer to the current file")
        if len(request.definition.model_dump_json().encode()) > 256 * 1024:
            raise ValueError("Saved view exceeds the 256 KiB limit")
        return await run_in_threadpool(partial(self._save_view, scope, request))

    async def save_preferences(self, scope: ViewerScope, request: PreferenceUpdate) -> Preferences:
        """Reject stale preference writes instead of overwriting newer changes."""
        return await run_in_threadpool(partial(self._save_preferences, scope, request))

    async def delete_view(self, scope: ViewerScope, request: DeleteViewRequest) -> str:
        """Remove one matching private definition without changing query results."""
        return await run_in_threadpool(partial(self._delete_view, scope, request))

    async def close(self) -> None:
        """Release the database file after pending calls finish."""
        await run_in_threadpool(self._close)

    def _load(self, scope: ViewerScope) -> ViewerStoredState:
        with self._lock:
            connection = self._connect()
            preferences = self._preferences(connection, scope)
            rows = connection.execute(
                "SELECT id, name, definition, revision FROM saved_views "
                "WHERE team_id = ? AND user_id = ? AND file_id = ? ORDER BY name, id",
                [scope.team_id, scope.user_id, scope.file_id],
            ).fetchall()
            views = tuple(
                SavedView(
                    id=row[0], name=row[1], definition=SavedViewDefinition.model_validate_json(row[2]), revision=row[3]
                )
                for row in rows
            )
            return ViewerStoredState(scope=scope, preferences=preferences, views=views)

    def _save_view(self, scope: ViewerScope, request: SaveViewRequest) -> SavedView:
        with self._lock:
            connection = self._connect()
            owner = [scope.team_id, scope.user_id, scope.file_id]
            if request.view_id is None:
                count = connection.execute(
                    "SELECT count(*) FROM saved_views WHERE team_id = ? AND user_id = ? AND file_id = ?", owner
                ).fetchone()
                if count is not None and count[0] >= MAX_SAVED_VIEWS:
                    raise StateCapacityError("Save up to 50 views per file")
                view_id, revision = uuid4().hex, 1
                connection.execute(
                    "INSERT INTO saved_views VALUES (?, ?, ?, ?, ?, ?, ?)",
                    [*owner, view_id, request.name.strip(), request.definition.model_dump_json(), revision],
                )
            else:
                previous = connection.execute(
                    "SELECT revision FROM saved_views WHERE team_id = ? AND user_id = ? AND file_id = ? AND id = ?",
                    [*owner, request.view_id],
                ).fetchone()
                if previous is None:
                    raise StateNotFound("Saved view not found")
                if previous[0] != request.expected_revision:
                    raise StateConflict("Saved view changed; reload before saving again")
                view_id, revision = request.view_id, previous[0] + 1
                connection.execute(
                    "UPDATE saved_views SET name = ?, definition = ?, revision = ? "
                    "WHERE team_id = ? AND user_id = ? AND file_id = ? AND id = ?",
                    [request.name.strip(), request.definition.model_dump_json(), revision, *owner, view_id],
                )
            return SavedView(id=view_id, name=request.name.strip(), definition=request.definition, revision=revision)

    def _delete_view(self, scope: ViewerScope, request: DeleteViewRequest) -> str:
        with self._lock:
            connection = self._connect()
            owner = [scope.team_id, scope.user_id, scope.file_id, request.view_id]
            previous = connection.execute(
                "SELECT revision FROM saved_views WHERE team_id = ? AND user_id = ? AND file_id = ? AND id = ?", owner
            ).fetchone()
            if previous is None:
                raise StateNotFound("Saved view not found")
            if previous[0] != request.expected_revision:
                raise StateConflict("Saved view changed; reload before deleting")
            connection.execute(
                "DELETE FROM saved_views WHERE team_id = ? AND user_id = ? AND file_id = ? AND id = ?", owner
            )
            return request.view_id

    def _save_preferences(self, scope: ViewerScope, request: PreferenceUpdate) -> Preferences:
        with self._lock:
            connection = self._connect()
            previous = self._preferences(connection, scope)
            if previous.revision != request.expected_revision:
                raise StateConflict("Preferences changed; reload before saving again")
            revision = previous.revision + 1
            connection.execute(
                "INSERT OR REPLACE INTO preferences VALUES (?, ?, ?, ?)",
                [scope.team_id, scope.user_id, request.theme, revision],
            )
            return Preferences(theme=request.theme, revision=revision)

    def _preferences(self, connection: duckdb.DuckDBPyConnection, scope: ViewerScope) -> Preferences:
        row = connection.execute(
            "SELECT theme, revision FROM preferences WHERE team_id = ? AND user_id = ?", [scope.team_id, scope.user_id]
        ).fetchone()
        return Preferences() if row is None else Preferences(theme=row[0], revision=row[1])

    def _connect(self) -> duckdb.DuckDBPyConnection:
        if self._connection is not None:
            return self._connection
        self._directory.mkdir(mode=0o700, parents=True, exist_ok=True)
        connection = duckdb.connect(str(self._directory / "viewer.duckdb"))
        try:
            connection.execute("BEGIN")
            connection.execute("CREATE TABLE IF NOT EXISTS state_schema (version INTEGER NOT NULL)")
            versions = connection.execute("SELECT version FROM state_schema").fetchall()
            if versions and versions != [(1,)]:
                raise ValueError("Unsupported viewer state schema version")
            connection.execute(
                "CREATE TABLE IF NOT EXISTS preferences (team_id VARCHAR, user_id VARCHAR, theme VARCHAR NOT NULL, "
                "revision BIGINT NOT NULL, PRIMARY KEY (team_id, user_id))"
            )
            connection.execute(
                "CREATE TABLE IF NOT EXISTS saved_views (team_id VARCHAR, user_id VARCHAR, file_id VARCHAR, "
                "id VARCHAR, name VARCHAR NOT NULL, definition VARCHAR NOT NULL, revision BIGINT NOT NULL, "
                "PRIMARY KEY (team_id, user_id, file_id, id))"
            )
            if not versions:
                connection.execute("INSERT INTO state_schema VALUES (1)")
            connection.execute("COMMIT")
        except BaseException:
            connection.close()
            raise
        self._connection = connection
        return connection

    def _close(self) -> None:
        with self._lock:
            if self._connection is not None:
                self._connection.close()
                self._connection = None
