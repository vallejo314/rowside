"""Serialize metadata access through one API-owned DuckDB connection."""

import asyncio
import json
from functools import partial
from pathlib import Path
from threading import Lock
from uuid import uuid4

import duckdb
from pydantic import TypeAdapter, ValidationError
from starlette.concurrency import run_in_threadpool

from rowside.async_cleanup import complete_cleanup
from rowside.domain.db_resource import database_scope_key
from rowside.domain.saved_view import (
    CopyToPrivateRequest,
    DatabaseSavedSource,
    DeleteViewRequest,
    Preferences,
    PreferenceUpdate,
    SavedSource,
    SavedView,
    SavedViewDefinition,
    SaveViewRequest,
    ShareViewRequest,
    UpdateSharedViewRequest,
    ViewerStoredState,
    ViewKind,
    ViewSource,
    normalize_view_name,
)
from rowside.domain.viewer_launch import SharedViewTarget, SlackThread, ViewMessage, ViewPublication
from rowside.domain.viewer_scope import ViewerScope
from rowside.viewer_state.schema import initialize_schema

MAX_SAVED_VIEWS = 50
MAX_SHARED_VIEWS = 50
MAX_SHARED_RECORDS = 500
MAX_PENDING_PUBLICATIONS = 10
_SOURCE_ADAPTER: TypeAdapter[ViewSource] = TypeAdapter(ViewSource)


class StateConflict(ValueError):
    """Report an update based on an obsolete stored revision."""


class StateNotFound(ValueError):
    """Hide records outside the current identity and file scope."""


class StateCapacityError(ValueError):
    """Limit the number of definitions stored for one user and file."""


class StateDeleted(StateNotFound):
    """Report a deleted shared record while retaining its source mapping."""


class StateStoreClosed(RuntimeError):
    """Reject metadata work after the store starts shutting down."""


class StateDataError(RuntimeError):
    """Report invalid stored view data or inconsistent source references."""


class ViewerStateStore:
    """Own one writable connection and run serialized calls off the event loop."""

    def __init__(self, directory: Path) -> None:
        """Retain the storage directory without opening it before first use."""
        self._directory = directory
        self._lock = Lock()
        self._connection: duckdb.DuckDBPyConnection | None = None
        self._closed = False
        self._close_task: asyncio.Task[None] | None = None

    async def load(self, scope: ViewerScope) -> ViewerStoredState:
        """Read personal preferences and views for the current file."""
        return await run_in_threadpool(partial(self._load, scope))

    async def save_view(self, scope: ViewerScope, request: SaveViewRequest) -> SavedView:
        """Create or conditionally replace a private view."""
        self._validate_definition(scope, request.definition)
        return await run_in_threadpool(partial(self._save_view, scope, request))

    async def save_preferences(self, scope: ViewerScope, request: PreferenceUpdate) -> Preferences:
        """Reject stale preference writes instead of overwriting newer changes."""
        return await run_in_threadpool(partial(self._save_preferences, scope, request))

    async def delete_view(self, scope: ViewerScope, request: DeleteViewRequest) -> str:
        """Remove one matching private definition without changing query results."""
        return await run_in_threadpool(partial(self._delete_view, scope, request))

    async def close(self) -> None:
        """Finish active database work and close permanently, rejecting queued or later calls.

        Concurrent callers share one cleanup attempt. Failed cleanup can be
        retried, but the store cannot reopen or accept new work.
        """
        self._closed = True
        if self._close_task is None or (
            self._close_task.done() and (self._close_task.cancelled() or self._close_task.exception() is not None)
        ):
            self._close_task = asyncio.create_task(run_in_threadpool(self._close))
        await complete_cleanup(self._close_task)

    async def get_shared(self, scope: ViewerScope, view_id: str) -> SharedViewTarget:
        """Read a shared target inside the caller's authorized file scope."""
        return await run_in_threadpool(partial(self._get_shared, scope, view_id))

    async def locate_shared_source(self, team_id: str, view_id: str) -> ViewSource:
        """Find the source for a verified Slack click before checking file access."""
        return await run_in_threadpool(partial(self._locate_shared_source, team_id, view_id))

    async def update_shared(self, scope: ViewerScope, request: UpdateSharedViewRequest) -> SavedView:
        """Update a shared revision using any authorized viewer's identity."""
        self._validate_definition(scope, request.definition)
        return await run_in_threadpool(partial(self._update_shared, scope, request))

    async def delete_shared(self, scope: ViewerScope, request: DeleteViewRequest) -> str:
        """Delete shared settings and retain the source for old cards."""
        return await run_in_threadpool(partial(self._delete_shared, scope, request))

    async def copy_to_private(self, scope: ViewerScope, request: CopyToPrivateRequest) -> SavedView:
        """Replace the caller's same-name private view with a shared revision."""
        return await run_in_threadpool(partial(self._copy_to_private, scope, request))

    async def reserve_share(
        self, scope: ViewerScope, request: ShareViewRequest, thread: SlackThread
    ) -> ViewPublication:
        """Reserve a name and publication before starting the Slack request."""
        return await run_in_threadpool(partial(self._reserve_share, scope, request, thread))

    async def finish_share(self, scope: ViewerScope, operation_id: str, message: ViewMessage) -> SavedView:
        """Record a confirmed reply and expose its shared view in file lists."""
        return await run_in_threadpool(partial(self._finish_share, scope, operation_id, message))

    async def fail_share(self, scope: ViewerScope, operation_id: str, *, uncertain: bool) -> None:
        """Keep uncertain posts reserved; release names after definite failure."""
        await run_in_threadpool(partial(self._fail_share, scope, operation_id, uncertain))

    async def shared_message(self, scope: ViewerScope, view_id: str) -> ViewMessage | None:
        """Read the app-owned reply location for a shared view."""
        return await run_in_threadpool(partial(self._shared_message, scope, view_id))

    def _load(self, scope: ViewerScope) -> ViewerStoredState:
        with self._lock:
            connection = self._connect()
            preferences = self._preferences(connection, scope)
            rows = connection.execute(
                "SELECT id, name, definition, revision FROM saved_views "
                "WHERE team_id = ? AND user_id = ? AND file_id = ? ORDER BY name, id",
                [scope.team_id, scope.user_id, scope.file_id],
            ).fetchall()
            views = tuple(self._read_view(scope, row[0], row[1], row[2], row[3]) for row in rows)
            shared = connection.execute(
                "SELECT id, name, definition, revision, source FROM shared_views "
                "WHERE team_id = ? AND file_id = ? AND state = 'published' ORDER BY name, id",
                [scope.team_id, scope.file_id],
            ).fetchall()
            views += tuple(
                self._read_view(
                    scope,
                    row[0],
                    row[1],
                    row[2],
                    row[3],
                    source=_parse_source(row[4], expected_key=scope.file_id),
                    kind="shared",
                )
                for row in shared
            )
            return ViewerStoredState(scope=scope, preferences=preferences, views=views)

    def _save_view(self, scope: ViewerScope, request: SaveViewRequest) -> SavedView:
        with self._lock:
            connection = self._connect()
            return self._write_private(connection, scope, request)

    def _write_private(
        self, connection: duckdb.DuckDBPyConnection, scope: ViewerScope, request: SaveViewRequest
    ) -> SavedView:
        owner = [scope.team_id, scope.user_id, scope.file_id]
        key = normalize_view_name(request.name)
        duplicate = connection.execute(
            "SELECT id FROM saved_views WHERE team_id = ? AND user_id = ? AND file_id = ? AND normalized_name = ?",
            [*owner, key],
        ).fetchone()
        if duplicate is not None and duplicate[0] != request.view_id:
            raise StateConflict("A private view with this name already exists")
        if request.view_id is None:
            count = connection.execute(
                "SELECT count(*) FROM saved_views WHERE team_id = ? AND user_id = ? AND file_id = ?", owner
            ).fetchone()
            if count is not None and count[0] >= MAX_SAVED_VIEWS:
                raise StateCapacityError("Save up to 50 private views per file")
            view_id, revision = uuid4().hex, 1
            connection.execute(
                "INSERT INTO saved_views VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
                [*owner, view_id, request.name, request.definition.model_dump_json(), revision, key],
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
                "UPDATE saved_views SET name = ?, definition = ?, revision = ?, normalized_name = ? "
                "WHERE team_id = ? AND user_id = ? AND file_id = ? AND id = ?",
                [request.name, request.definition.model_dump_json(), revision, key, *owner, view_id],
            )
        return SavedView(id=view_id, name=request.name, definition=request.definition, revision=revision)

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
        try:
            return Preferences() if row is None else Preferences(theme=row[0], revision=row[1])
        except ValidationError:
            raise StateDataError("Stored preferences are invalid") from None

    def _get_shared(self, scope: ViewerScope, view_id: str) -> SharedViewTarget:
        with self._lock:
            return self._read_shared(self._connect(), scope, view_id)

    def _read_shared(
        self, connection: duckdb.DuckDBPyConnection, scope: ViewerScope, view_id: str, *, for_retry: bool = False
    ) -> SharedViewTarget:
        """Validate shared data, exposing failed reservations only to their retry check."""
        row = connection.execute(
            "SELECT name, definition, revision, source, state FROM shared_views "
            "WHERE team_id = ? AND file_id = ? AND id = ?",
            [scope.team_id, scope.file_id, view_id],
        ).fetchone()
        if row is None or (row[4] == "failed" and not for_retry):
            raise StateNotFound("Shared view not found")
        if row[4] not in ("pending", "published", "unknown", "failed", "deleted"):
            raise StateDataError("Stored shared view has an invalid state")
        if for_retry and row[4] != "failed":
            raise StateDataError("Stored share reservation has an invalid state")
        source = _parse_source(row[3], expected_key=scope.file_id)
        view = None
        if row[4] != "deleted":
            view = self._read_view(scope, view_id, row[0], row[1], row[2], kind="shared", source=source)
        return SharedViewTarget(source=source, view=view)

    def _locate_shared_source(self, team_id: str, view_id: str) -> ViewSource:
        with self._lock:
            row = (
                self._connect()
                .execute(
                    "SELECT file_id, source FROM shared_views WHERE team_id = ? AND id = ? AND state != 'failed'",
                    [team_id, view_id],
                )
                .fetchone()
            )
            if row is None:
                raise StateNotFound("Shared view not found")
            return _parse_source(row[1], expected_key=row[0])

    def _require_shared(
        self, connection: duckdb.DuckDBPyConnection, scope: ViewerScope, view_id: str, revision: int
    ) -> SavedView:
        target = self._read_shared(connection, scope, view_id)
        if target.view is None:
            raise StateDeleted("This shared view was deleted.")
        state = connection.execute(
            "SELECT state FROM shared_views WHERE team_id = ? AND file_id = ? AND id = ?",
            [scope.team_id, scope.file_id, view_id],
        ).fetchone()
        if state is None or state[0] != "published":
            raise StateConflict("Sharing is not complete; reopen the view before changing it")
        if target.view.revision != revision:
            raise StateConflict("Shared view changed; reopen it before saving again")
        return target.view

    def _update_shared(self, scope: ViewerScope, request: UpdateSharedViewRequest) -> SavedView:
        with self._lock:
            connection = self._connect()
            self._require_shared(connection, scope, request.view_id, request.expected_revision)
            self._require_shared_name(connection, scope, request.name, request.view_id)
            revision = request.expected_revision + 1
            connection.execute(
                "UPDATE shared_views SET name = ?, normalized_name = ?, definition = ?, source = ?, revision = ?, "
                "last_editor = ? WHERE team_id = ? AND file_id = ? AND id = ?",
                [
                    request.name,
                    normalize_view_name(request.name),
                    request.definition.model_dump_json(),
                    request.definition.source.model_dump_json(),
                    revision,
                    scope.user_id,
                    scope.team_id,
                    scope.file_id,
                    request.view_id,
                ],
            )
            return SavedView(
                id=request.view_id, name=request.name, definition=request.definition, revision=revision, kind="shared"
            )

    def _delete_shared(self, scope: ViewerScope, request: DeleteViewRequest) -> str:
        with self._lock:
            connection = self._connect()
            self._require_shared(connection, scope, request.view_id, request.expected_revision)
            connection.execute(
                "UPDATE shared_views SET state = 'deleted', name = NULL, normalized_name = NULL, definition = NULL, "
                "revision = revision + 1, last_editor = ? WHERE team_id = ? AND file_id = ? AND id = ?",
                [scope.user_id, scope.team_id, scope.file_id, request.view_id],
            )
            return request.view_id

    def _copy_to_private(self, scope: ViewerScope, request: CopyToPrivateRequest) -> SavedView:
        with self._lock:
            connection = self._connect()
            shared = self._require_shared(connection, scope, request.shared_view_id, request.expected_revision)
            previous = connection.execute(
                "SELECT id, revision FROM saved_views WHERE team_id = ? AND user_id = ? AND file_id "
                "= ? AND normalized_name = ?",
                [scope.team_id, scope.user_id, scope.file_id, normalize_view_name(shared.name)],
            ).fetchone()
            try:
                copy = SaveViewRequest(
                    name=shared.name,
                    definition=shared.definition,
                    view_id=previous[0] if previous else None,
                    expected_revision=previous[1] if previous else None,
                )
            except ValidationError:
                raise StateDataError("Stored private view metadata is invalid") from None
            return self._write_private(connection, scope, copy)

    def _require_shared_name(
        self, connection: duckdb.DuckDBPyConnection, scope: ViewerScope, name: str, view_id: str | None = None
    ) -> None:
        duplicate = connection.execute(
            "SELECT id FROM shared_views WHERE team_id = ? AND file_id = ? AND normalized_name = ?",
            [scope.team_id, scope.file_id, normalize_view_name(name)],
        ).fetchone()
        if duplicate is not None and duplicate[0] != view_id:
            raise StateConflict("A shared view with this name already exists; choose another name")

    def _reserve_share(self, scope: ViewerScope, request: ShareViewRequest, thread: SlackThread) -> ViewPublication:
        with self._lock:
            connection = self._connect()
            owner = [scope.team_id, scope.user_id, request.operation_id]
            existing = connection.execute(
                "SELECT file_id, request, view_id, destination, status FROM view_publications "
                "WHERE team_id = ? AND user_id = ? AND operation_id = ?",
                owner,
            ).fetchone()
            if existing is not None:
                if (
                    existing[0] != scope.file_id
                    or existing[1] != request.model_dump_json()
                    or existing[3] != thread.model_dump_json()
                ):
                    raise StateConflict("This share request ID was already used for different content")
                if existing[4] == "posted":
                    target = self._read_shared(connection, scope, existing[2])
                    if target.view is None:
                        raise StateDeleted("This shared view was deleted.")
                    message = self._read_message(connection, scope, existing[2])
                    if message is None:
                        raise StateConflict("The recorded reply is unavailable. Check the thread before retrying.")
                    return ViewPublication(view=target.view, thread=thread, message=message)
                if existing[4] in ("posting", "unknown"):
                    raise StateConflict("The previous share may already have posted. Check the thread before retrying.")
                if existing[4] != "failed":
                    raise StateDataError("Stored publication has an invalid status")
            source = connection.execute(
                "SELECT name, definition, revision FROM saved_views WHERE team_id = ? AND user_id = "
                "? AND file_id = ? AND id = ?",
                [scope.team_id, scope.user_id, scope.file_id, request.private_view_id],
            ).fetchone()
            if source is None:
                raise StateNotFound("Private view not found")
            if source[2] != request.expected_revision:
                raise StateConflict("Private view changed; save your changes and share again")
            self._require_shared_name(connection, scope, request.name)
            counts = connection.execute(
                "SELECT count(*), count(*) FILTER (WHERE state != 'deleted' AND state != 'failed') FROM shared_views "
                "WHERE team_id = ? AND file_id = ?",
                [scope.team_id, scope.file_id],
            ).fetchone()
            pending = connection.execute(
                "SELECT count(*) FROM view_publications WHERE team_id = ? AND user_id = ? AND "
                "file_id = ? AND status IN ('posting', 'unknown')",
                [scope.team_id, scope.user_id, scope.file_id],
            ).fetchone()
            if counts and (counts[0] - bool(existing) >= MAX_SHARED_RECORDS or counts[1] >= MAX_SHARED_VIEWS):
                raise StateCapacityError("Shared view storage limit reached for this source")
            if pending and pending[0] >= MAX_PENDING_PUBLICATIONS:
                raise StateCapacityError("Too many unresolved shares for this source")
            view_id = existing[2] if existing else uuid4().hex
            definition = self._read_definition(scope, source[1])
            if existing:
                retained = self._read_shared(connection, scope, view_id, for_retry=True)
                if retained.view is None or retained.view.definition != definition:
                    raise StateDataError("Stored share reservation is inconsistent with its private view")
            connection.execute("BEGIN")
            try:
                if existing:
                    connection.execute(
                        "UPDATE shared_views SET name = ?, normalized_name = ?, state = 'pending' "
                        "WHERE team_id = ? AND file_id = ? AND id = ?",
                        [request.name, normalize_view_name(request.name), scope.team_id, scope.file_id, view_id],
                    )
                    connection.execute(
                        "UPDATE view_publications SET status = 'posting' WHERE team_id = ? AND "
                        "user_id = ? AND operation_id = ?",
                        owner,
                    )
                else:
                    connection.execute(
                        "INSERT INTO shared_views VALUES (?, ?, ?, ?, ?, ?, ?, 1, ?, ?, 'pending', NULL)",
                        [
                            scope.team_id,
                            scope.file_id,
                            view_id,
                            request.name,
                            normalize_view_name(request.name),
                            source[1],
                            definition.source.model_dump_json(),
                            scope.user_id,
                            scope.user_id,
                        ],
                    )
                    connection.execute(
                        "INSERT INTO view_publications VALUES (?, ?, ?, ?, ?, ?, ?, 'posting')",
                        [*owner, scope.file_id, request.model_dump_json(), view_id, thread.model_dump_json()],
                    )
                connection.execute("COMMIT")
            except BaseException:
                connection.execute("ROLLBACK")
                raise
            return ViewPublication(
                view=SavedView(id=view_id, name=request.name, definition=definition, revision=1, kind="shared"),
                thread=thread,
            )

    def _finish_share(self, scope: ViewerScope, operation_id: str, message: ViewMessage) -> SavedView:
        with self._lock:
            connection = self._connect()
            row = connection.execute(
                "SELECT view_id, destination, status FROM view_publications WHERE team_id = ? AND "
                "user_id = ? AND operation_id = ? AND file_id = ?",
                [scope.team_id, scope.user_id, operation_id, scope.file_id],
            ).fetchone()
            if row is None:
                raise StateNotFound("Share request not found")
            try:
                thread = SlackThread.model_validate_json(row[1])
            except ValidationError:
                raise StateDataError("Stored publication destination is invalid") from None
            if message.channel_id != thread.channel_id:
                raise StateConflict("Slack returned a reply in a different conversation")
            if row[2] not in ("posting", "posted", "unknown"):
                raise StateConflict("Share request is not awaiting a reply")
            target = self._read_shared(connection, scope, row[0])
            if target.view is None:
                raise StateDeleted("This shared view was deleted.")
            if row[2] == "posted":
                if self._read_message(connection, scope, row[0]) != message:
                    raise StateConflict("Share request was already confirmed with a different reply")
                return target.view
            connection.execute("BEGIN")
            try:
                connection.execute(
                    "UPDATE shared_views SET state = 'published', message = ? WHERE team_id = ? AND "
                    "file_id = ? AND id = ? AND state != 'deleted'",
                    [message.model_dump_json(), scope.team_id, scope.file_id, row[0]],
                )
                connection.execute(
                    "UPDATE view_publications SET status = 'posted' WHERE team_id = ? AND user_id = "
                    "? AND operation_id = ?",
                    [scope.team_id, scope.user_id, operation_id],
                )
                connection.execute("COMMIT")
            except BaseException:
                connection.execute("ROLLBACK")
                raise
            return target.view

    def _fail_share(self, scope: ViewerScope, operation_id: str, uncertain: bool) -> None:
        with self._lock:
            connection = self._connect()
            row = connection.execute(
                "SELECT view_id FROM view_publications WHERE team_id = ? AND user_id = ? AND "
                "operation_id = ? AND file_id = ? AND status = 'posting'",
                [scope.team_id, scope.user_id, operation_id, scope.file_id],
            ).fetchone()
            if row is None:
                return
            status = "unknown" if uncertain else "failed"
            connection.execute("BEGIN")
            try:
                connection.execute(
                    "UPDATE view_publications SET status = ? WHERE team_id = ? AND user_id = ? AND operation_id = ?",
                    [status, scope.team_id, scope.user_id, operation_id],
                )
                connection.execute(
                    "UPDATE shared_views SET state = ?, normalized_name = CASE WHEN ? THEN "
                    "normalized_name ELSE NULL END WHERE team_id = ? AND file_id = ? AND id = ?",
                    [status, uncertain, scope.team_id, scope.file_id, row[0]],
                )
                connection.execute("COMMIT")
            except BaseException:
                connection.execute("ROLLBACK")
                raise

    def _shared_message(self, scope: ViewerScope, view_id: str) -> ViewMessage | None:
        with self._lock:
            return self._read_message(self._connect(), scope, view_id)

    def _read_message(
        self, connection: duckdb.DuckDBPyConnection, scope: ViewerScope, view_id: str
    ) -> ViewMessage | None:
        row = connection.execute(
            "SELECT message FROM shared_views WHERE team_id = ? AND file_id = ? AND id = ?",
            [scope.team_id, scope.file_id, view_id],
        ).fetchone()
        try:
            return ViewMessage.model_validate_json(row[0]) if row and row[0] is not None else None
        except ValidationError:
            raise StateDataError("Stored view message is invalid") from None

    def _read_view(
        self,
        scope: ViewerScope,
        view_id: str,
        name: str,
        raw_definition: str,
        revision: int,
        *,
        kind: ViewKind = "private",
        source: ViewSource | None = None,
    ) -> SavedView:
        """Validate a stored view without including its contents in errors."""
        definition = self._read_definition(scope, raw_definition, source=source)
        try:
            return SavedView(id=view_id, name=name, definition=definition, revision=revision, kind=kind)
        except ValidationError:
            raise StateDataError("Stored view metadata is invalid") from None

    def _read_definition(
        self, scope: ViewerScope, raw: str, *, source: ViewSource | None = None
    ) -> SavedViewDefinition:
        """Reject invalid stored definitions without exposing their contents."""
        try:
            definition = SavedViewDefinition.model_validate_json(raw)
        except ValueError:
            raise StateDataError("Stored view definition is invalid") from None
        if _source_key(definition.source) != scope.file_id:
            raise StateDataError("Stored view source is inconsistent with its scope")
        if source is not None and definition.source != source:
            raise StateDataError("Stored view source is inconsistent with its definition")
        return definition

    def _validate_definition(self, scope: ViewerScope, definition: SavedViewDefinition) -> None:
        if _source_key(definition.source) != scope.file_id:
            source_kind = "file" if isinstance(definition.source, SavedSource) else "database resource"
            raise ValueError(f"A saved view must refer to the current {source_kind}")
        if len(definition.model_dump_json().encode()) > 256 * 1024:
            raise ValueError("Saved view exceeds the 256 KiB limit")

    def _connect(self) -> duckdb.DuckDBPyConnection:
        if self._closed:
            raise StateStoreClosed("Viewer state store is closed")
        if self._connection is not None:
            return self._connection
        self._directory.mkdir(mode=0o700, parents=True, exist_ok=True)
        connection = duckdb.connect(str(self._directory / "viewer.duckdb"))
        try:
            initialize_schema(connection)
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


def _source_key(source: ViewSource) -> str:
    if isinstance(source, SavedSource):
        return source.file_id
    assert isinstance(source, DatabaseSavedSource)
    return database_scope_key(source.resource_id, source.engine)


def _parse_source(raw: str, *, expected_key: str) -> ViewSource:
    try:
        value = json.loads(raw)
        if isinstance(value, dict) and "kind" not in value and "file_id" in value:
            value = {"kind": "file", **value}
        source = _SOURCE_ADAPTER.validate_python(value)
    except (ValueError, TypeError):
        raise StateDataError("Stored view source is invalid") from None
    if _source_key(source) != expected_key:
        raise StateDataError("Stored view source is inconsistent with its scope")
    return source
