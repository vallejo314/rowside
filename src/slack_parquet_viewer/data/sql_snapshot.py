"""Hold recent SQL results in worker-local DuckDB tables."""

import math
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from dataclasses import dataclass
from time import monotonic
from uuid import uuid4

import duckdb
from cachetools import LRUCache

from slack_parquet_viewer.data.row_display import MAX_DISPLAY_COLUMNS, columns_for_relation
from slack_parquet_viewer.data.sql_identifiers import quoted_identifier
from slack_parquet_viewer.data.sql_query import query_relation
from slack_parquet_viewer.domain.query_errors import InvalidSqlError, RowBlockTooLargeError
from slack_parquet_viewer.domain.query_errors import SqlSnapshotTooLargeError as SqlSnapshotTooLargeError
from slack_parquet_viewer.domain.query_errors import UnknownSqlSnapshotError as UnknownSqlSnapshotError
from slack_parquet_viewer.domain.schema import Column

DEFAULT_MAX_SNAPSHOTS = 2
DEFAULT_IDLE_SECONDS = 600.0
MAX_SNAPSHOT_ROWS = 100_000


@dataclass(frozen=True)
class SqlSnapshot:
    """Identify a frozen SQL result and its stored row order."""

    result_id: str
    columns: tuple[Column, ...]
    table_name: str
    order_column: str


class SqlSnapshotCache:
    """Keep SELECT results in worker-local temporary tables with idle and LRU eviction."""

    def __init__(
        self,
        connection: duckdb.DuckDBPyConnection,
        *,
        max_snapshots: int = DEFAULT_MAX_SNAPSHOTS,
        max_rows: int = MAX_SNAPSHOT_ROWS,
        idle_seconds: float = DEFAULT_IDLE_SECONDS,
        clock: Callable[[], float] = monotonic,
    ) -> None:
        """Configure the cache for one restricted worker connection.

        Args:
            connection: Worker-owned connection with its resource limits set.
            max_snapshots: Maximum number of stored results in this worker.
            max_rows: Maximum number of rows in one stored result.
            idle_seconds: Time after the last access before a result expires.
            clock: Monotonic clock used for expiry.

        Raises:
            ValueError: If a cache limit is not positive and finite.
        """
        if max_snapshots < 1 or max_rows < 1 or not math.isfinite(idle_seconds) or idle_seconds <= 0:
            raise ValueError("Snapshot limits must be positive and finite")
        self._connection = connection
        self._max_rows = max_rows
        self._idle_seconds = idle_seconds
        self._clock = clock
        self._entries: LRUCache[str, SqlSnapshot] = LRUCache(maxsize=max_snapshots)
        self._last_access: dict[str, float] = {}

    def create(self, sql: str) -> SqlSnapshot:
        """Materialize one SELECT with its original row order in a temporary table.

        Args:
            sql: One SELECT against the assigned ``data`` view.

        Returns:
            An opaque result ID with the user's ordered output columns.

        Raises:
            InvalidSqlError: If the SELECT is invalid or its columns are ambiguous.
            RowBlockTooLargeError: If the result exceeds the preview column limit.
            SqlSnapshotTooLargeError: If the result exceeds the preview row limit.
        """
        with self.stage(sql) as snapshot:
            return snapshot

    @contextmanager
    def stage(self, sql: str) -> Iterator[SqlSnapshot]:
        """Keep a materialized result staged until the context exits normally.

        If the context body raises, drop the candidate and preserve existing cache entries.
        """
        snapshot = self._materialize(sql)
        try:
            yield snapshot
            now = self._clock()
            self._expire(now)
            if len(self._entries) >= self._entries.maxsize:
                self._evict_oldest()
            self._entries[snapshot.result_id] = snapshot
            self._last_access[snapshot.result_id] = now
        except BaseException:
            self._connection.execute(f"DROP TABLE {quoted_identifier(snapshot.table_name)}")
            raise

    def get(self, result_id: str) -> SqlSnapshot:
        """Return a live result and mark it recently used.

        Raises:
            UnknownSqlSnapshotError: If the result expired or was evicted.
        """
        now = self._clock()
        self._expire(now)
        snapshot = self._entries.get(result_id)
        if snapshot is None:
            raise UnknownSqlSnapshotError("SQL result expired; run the query again")
        self._last_access[result_id] = now
        return snapshot

    def close(self) -> None:
        """Drop all cached tables before the worker connection closes."""
        while self._entries:
            self._evict_oldest()

    def _materialize(self, sql: str) -> SqlSnapshot:
        """Create a bounded temporary table without publishing it or evicting entries."""
        try:
            relation = query_relation(sql, self._connection)
            columns = columns_for_relation(relation)
        except duckdb.Error as error:
            raise InvalidSqlError(str(error)[:1024]) from error
        if len(columns) > MAX_DISPLAY_COLUMNS:
            raise RowBlockTooLargeError(f"Preview supports at most {MAX_DISPLAY_COLUMNS} columns")
        if len({column.name.casefold() for column in columns}) != len(columns):
            raise InvalidSqlError("Query result columns need unique names; add AS aliases")

        result_id, order_column = self._new_identifiers(columns)
        snapshot = SqlSnapshot(
            result_id=result_id,
            columns=columns,
            table_name=f"spv_result_{result_id}",
            order_column=order_column,
        )
        try:
            self._connection.execute(
                f"CREATE TEMP TABLE {quoted_identifier(snapshot.table_name)} AS "
                f"SELECT row_number() OVER () AS {quoted_identifier(order_column)}, result.* "
                f"FROM ({relation.sql_query()}) AS result LIMIT {self._max_rows + 1}"
            )
        except duckdb.Error as error:
            raise InvalidSqlError(str(error)[:1024]) from error
        try:
            row_count = self._connection.execute(
                f"SELECT count(*) FROM {quoted_identifier(snapshot.table_name)}"
            ).fetchone()
            assert row_count is not None
            if row_count[0] > self._max_rows:
                raise SqlSnapshotTooLargeError(f"Result exceeds {self._max_rows:,} rows; add WHERE or LIMIT")
        except BaseException:
            self._connection.execute(f"DROP TABLE {quoted_identifier(snapshot.table_name)}")
            raise
        return snapshot

    def _new_identifiers(self, columns: tuple[Column, ...]) -> tuple[str, str]:
        """Avoid hiding a user column behind the internal row position."""
        names = {column.name.casefold() for column in columns}
        while True:
            result_id = uuid4().hex
            order_column = f"spv_order_{result_id}"
            if order_column.casefold() not in names:
                return result_id, order_column

    def _expire(self, now: float) -> None:
        """Drop tables whose result IDs have not been used recently."""
        for result_id, last_access in tuple(self._last_access.items()):
            if now - last_access >= self._idle_seconds:
                snapshot = self._entries[result_id]
                self._connection.execute(f"DROP TABLE {quoted_identifier(snapshot.table_name)}")
                del self._entries[result_id]
                del self._last_access[result_id]

    def _evict_oldest(self) -> None:
        """Drop the least recently used table and forget its result ID."""
        result_id, snapshot = self._entries.popitem()
        try:
            self._connection.execute(f"DROP TABLE {quoted_identifier(snapshot.table_name)}")
        except duckdb.Error:
            self._entries[result_id] = snapshot
            raise
        del self._last_access[result_id]
