"""Store bounded database results after their source connections close."""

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
    """Enforce per-viewer and aggregate budgets for typed results."""

    def __init__(self, *, export_directory: Path | None = None) -> None:
        """Allow only an optional worker-owned export directory."""
        self._entries: OrderedDict[str, _Entry] = OrderedDict()
        self._lock = Lock()
        self._export_directory = export_directory

    def new_connection(self, result_id: str) -> duckdb.DuckDBPyConnection:
        """Create a result-local DuckDB store with no external reads."""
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
        """Return the only file path a result connection may export to."""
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
        """Publish a complete result, evicting idle entries only when admission can succeed."""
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
        """Bind result access to its owner and resource while it is in use."""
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
        """Release every result when its worker stops."""
        with self._lock:
            for key in tuple(self._entries):
                self._discard(key)

    def remove(self, owner: str, resource_id: str, result_id: str) -> None:
        """Drop a result that could not complete its initial Run response."""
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
