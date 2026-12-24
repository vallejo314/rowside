"""Thread-safe snapshot store (`DatabaseSnapshotStore`) for materialized database results.

Retains completed PostgreSQL and StarRocks results in per-snapshot locked
in-memory DuckDB connections after releasing the upstream database connections,
enforcing per-viewer, aggregate count, byte, and idle-time budgets.
"""

from collections import OrderedDict
from collections.abc import Iterator
from contextlib import contextmanager
from dataclasses import dataclass, field
from pathlib import Path
from threading import Lock
from time import monotonic

import duckdb

from rowside.data.sql_snapshot import SqlSnapshot
from rowside.domain.query_errors import SqlSnapshotTooLargeError, UnknownSqlSnapshotError
from rowside.domain.schema import Column

MAX_DATABASE_SNAPSHOTS = 8
MAX_DATABASE_SNAPSHOTS_PER_VIEWER = 2
MAX_DATABASE_SNAPSHOT_BYTES = 64 * 1024 * 1024
DATABASE_SNAPSHOT_IDLE_SECONDS = 600


@dataclass
class _Entry:
    owner: str
    viewer_key: str
    resource_id: str
    snapshot: SqlSnapshot
    connection: duckdb.DuckDBPyConnection
    size_bytes: int
    last_used: float
    active: int = 0
    lock: Lock = field(default_factory=Lock)


class DatabaseSnapshotStore:
    """Owner-scoped, thread-safe cache of materialized database snapshots.

    Each published snapshot owns an isolated in-memory DuckDB connection and a
    per-entry lock so concurrent readers on different snapshots run in parallel
    while callers on the same snapshot serialize safely.

    Enforces `MAX_DATABASE_SNAPSHOTS_PER_VIEWER` (2), `MAX_DATABASE_SNAPSHOTS`
    (8), and `MAX_DATABASE_SNAPSHOT_BYTES` (64 MiB). Idle entries unused for at
    least `DATABASE_SNAPSHOT_IDLE_SECONDS` (600 s) are expired on `publish()`
    and `acquire()`; entries currently checked out via `acquire()` are never
    expired or evicted.
    """

    def __init__(self, *, export_directory: Path | None = None) -> None:
        """Initialize the store with an optional worker-owned `export_directory` for Parquet exports."""
        self._entries: OrderedDict[str, _Entry] = OrderedDict()
        self._lock = Lock()
        self._export_directory = export_directory

    def new_connection(self, result_id: str) -> duckdb.DuckDBPyConnection:
        """Open a locked in-memory DuckDB connection for staging one snapshot.

        Configures `threads = 1`, `memory_limit = '64MiB'`,
        `max_temp_directory_size = '32MiB'`, disables external access and
        extension auto-install/autoload, and sets `lock_configuration = true`.
        When `export_directory` is configured, allows only `export_path(result_id)`
        in `allowed_paths`. Closes the connection if setup fails; otherwise the
        caller owns closing it until `publish()` succeeds.
        """
        connection = duckdb.connect(":memory:")
        try:
            if self._export_directory is not None:
                path = self.export_path(result_id)
                connection.execute("SET allowed_paths = ?", [[str(path)]])
            connection.execute("SET threads = 1")
            connection.execute("SET memory_limit = '64MiB'")
            connection.execute("SET max_temp_directory_size = '32MiB'")
            connection.execute("SET enable_external_access = false")
            connection.execute("SET autoinstall_known_extensions = false")
            connection.execute("SET autoload_known_extensions = false")
            connection.execute("SET lock_configuration = true")
        except Exception:
            connection.close()
            raise
        return connection

    def export_path(self, result_id: str) -> Path:
        """Return the resolved `<export_directory>/<result_id>.parquet` scratch path.

        Raises:
            ValueError: If `export_directory` was not configured on this store.
        """
        if self._export_directory is None:
            raise ValueError("Export directory is not configured")
        return (self._export_directory / f"{result_id}.parquet").resolve()

    def publish(
        self,
        *,
        owner: str,
        viewer_key: str,
        resource_id: str,
        result_id: str,
        columns: tuple[Column, ...],
        table_name: str,
        order_column: str,
        connection: duckdb.DuckDBPyConnection,
        size_bytes: int,
    ) -> None:
        """Publish a materialized snapshot and take ownership of `connection`.

        Rejects `size_bytes > MAX_DATABASE_SNAPSHOT_BYTES` before touching
        existing entries. Otherwise expires inactive idle entries (which stay
        removed even if admission later fails), then plans LRU evictions among
        inactive entries (this `viewer_key`'s oldest entries first, then
        globally) until per-viewer, aggregate count, and `size_bytes` budgets
        fit. Evicts non-expired entries only after confirming the new snapshot
        fits; on failure, the caller retains ownership of `connection` and must
        close it.

        Raises:
            SqlSnapshotTooLargeError: If `size_bytes` exceeds
                `MAX_DATABASE_SNAPSHOT_BYTES` or active checkouts prevent
                freeing enough slots or bytes.
        """
        if size_bytes > MAX_DATABASE_SNAPSHOT_BYTES:
            raise SqlSnapshotTooLargeError("Result exceeds the worker snapshot budget")
        with self._lock:
            self._expire()
            remaining = self._entries.copy()
            evictions = []
            while (
                sum(item.viewer_key == viewer_key for item in remaining.values()) >= MAX_DATABASE_SNAPSHOTS_PER_VIEWER
            ):
                own_candidate = next(
                    (key for key, item in remaining.items() if item.viewer_key == viewer_key and item.active == 0),
                    None,
                )
                if own_candidate is None:
                    raise SqlSnapshotTooLargeError("This viewer's result slots are currently in use")
                remaining.pop(own_candidate)
                evictions.append(own_candidate)
            while (
                len(remaining) >= MAX_DATABASE_SNAPSHOTS
                or sum(item.size_bytes for item in remaining.values()) + size_bytes > MAX_DATABASE_SNAPSHOT_BYTES
            ):
                candidate = next((key for key, item in remaining.items() if item.active == 0), None)
                if candidate is None:
                    raise SqlSnapshotTooLargeError("All result slots are currently in use")
                remaining.pop(candidate)
                evictions.append(candidate)

            for candidate in evictions:
                self._discard(candidate)
            self._entries[result_id] = _Entry(
                owner=owner,
                viewer_key=viewer_key,
                resource_id=resource_id,
                snapshot=SqlSnapshot(
                    result_id=result_id, columns=columns, table_name=table_name, order_column=order_column
                ),
                connection=connection,
                size_bytes=size_bytes,
                last_used=monotonic(),
            )

    @contextmanager
    def acquire(
        self, owner: str, resource_id: str, result_id: str
    ) -> Iterator[tuple[SqlSnapshot, duckdb.DuckDBPyConnection]]:
        """Check out `(snapshot, connection)` for `owner`, `resource_id`, and `result_id`.

        Expires idle entries, verifies ownership and resource scope, refreshes
        LRU order and idle timestamp, pins the entry against expiry, eviction,
        and `remove()`, and holds the entry's lock while yielded to serialize
        queries on that connection.

        Raises:
            UnknownSqlSnapshotError: If `result_id` is unknown, expired, or
                owned by a different `owner` or `resource_id`.
        """
        with self._lock:
            self._expire()
            entry = self._entries.get(result_id)
            if entry is None or entry.owner != owner or entry.resource_id != resource_id:
                raise UnknownSqlSnapshotError("SQL result expired or is unavailable")
            entry.active += 1
            entry.last_used = monotonic()
            self._entries.move_to_end(result_id)
        try:
            with entry.lock:
                yield entry.snapshot, entry.connection
        finally:
            with self._lock:
                entry.active -= 1

    def close(self) -> None:
        """Close and discard every stored snapshot connection during worker shutdown.

        Callers must ensure all `acquire()` checkouts have exited first; this
        method closes connections unconditionally without waiting on per-entry locks.
        """
        with self._lock:
            for key in tuple(self._entries):
                self._discard(key)

    def remove(self, owner: str, resource_id: str, result_id: str) -> None:
        """Discard `result_id` if it matches `owner` and `resource_id` and is not checked out.

        Used to roll back a newly published snapshot when building its initial
        Run response fails. No-op if the entry is absent, mismatched, or active.
        """
        with self._lock:
            entry = self._entries.get(result_id)
            if entry is not None and entry.owner == owner and entry.resource_id == resource_id and entry.active == 0:
                self._discard(result_id)

    def _expire(self) -> None:
        now = monotonic()
        for key, item in tuple(self._entries.items()):
            if item.active == 0 and now - item.last_used >= DATABASE_SNAPSHOT_IDLE_SECONDS:
                self._discard(key)

    def _discard(self, result_id: str) -> None:
        entry = self._entries.pop(result_id)
        entry.connection.close()
