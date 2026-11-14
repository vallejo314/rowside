"""Schedule fair PostgreSQL reads inside one resource worker."""

import sys
from concurrent.futures import Future, ThreadPoolExecutor
from dataclasses import dataclass
from functools import partial
from pathlib import Path
from threading import Lock, RLock
from typing import Any

import psycopg
from psycopg_pool import ConnectionPool, PoolTimeout, TooManyRequests
from pydantic import ValidationError

from rowside.data.db_snapshot import DatabaseSnapshotStore
from rowside.data.pg_snapshot import materialize_pg_read
from rowside.data.snapshot_query import fetch_snapshot_rows
from rowside.domain.db_query import (
    DatabaseCatalog,
    DatabaseColumnInfo,
    DatabaseSourceUnavailable,
)
from rowside.domain.query_errors import SqlSnapshotTooLargeError
from rowside.domain.query_session import QueryRunResult
from rowside.worker.db_execution import database_operation_response
from rowside.worker.db_protocol import (
    DatabaseOperationResult,
    DatabaseWorkerRequest,
    DatabaseWorkerResponse,
    DatabaseWorkerStart,
)
from rowside.worker.db_scheduler import FairRequestQueue
from rowside.worker.db_snapshot_ops import execute_database_snapshot_operation
from rowside.worker.db_wire import serve_database_requests, write_database_response


@dataclass
class _Active:
    viewer_key: str
    connection: psycopg.Connection[Any] | None = None
    cancelled: bool = False


class PgWorkerEngine:
    """Share a small pool and admit one active job per viewer in round-robin order."""

    def __init__(self, start: DatabaseWorkerStart, store: DatabaseSnapshotStore) -> None:
        """Open a low-idle pool for the worker's single configured source."""
        if start.kind != "postgres" or start.transport == "starrocks_demo":
            raise ValueError("PostgreSQL worker requires a PostgreSQL source")
        self._store = store
        self._resource_id = start.resource_id
        self._max_export_bytes = start.max_export_bytes
        self._max_response_bytes = start.max_response_bytes
        self._pool: ConnectionPool[psycopg.Connection[Any]] = ConnectionPool(
            kwargs={
                "host": start.host,
                "port": start.port,
                "dbname": start.database,
                "user": start.username,
                "password": start.password.get_secret_value(),
                "sslmode": "disable" if start.transport == "isolated_local" else "verify-full",
                "autocommit": True,
                "connect_timeout": 5,
            },
            min_size=0,
            max_size=start.pool_max,
            max_waiting=start.pool_max,
            max_lifetime=1800,
            max_idle=300,
            timeout=7,
            check=ConnectionPool.check_connection,
            open=True,
        )
        self._executor = ThreadPoolExecutor(max_workers=start.pool_max, thread_name_prefix="pg-read")
        self._max_active = start.pool_max
        self._lock = RLock()
        self._output_lock = Lock()
        self._queue = FairRequestQueue()
        self._active: dict[str, _Active] = {}
        self._closing = False

    def submit(self, request: DatabaseWorkerRequest) -> None:
        """Queue a bounded request and dispatch fairly across viewers."""
        with self._lock:
            if self._closing:
                self._write(DatabaseWorkerResponse(request_id=request.request_id, error="source_unavailable"))
                return
            rejection = self._queue.admit(request, self._active)
            if rejection == "full":
                self._write(
                    DatabaseWorkerResponse(
                        request_id=request.request_id, error="capacity", detail="Reader queue is full"
                    )
                )
                return
            if rejection == "duplicate":
                self._write(
                    DatabaseWorkerResponse(request_id=request.request_id, error="capacity", detail="Duplicate request")
                )
                return
            self._dispatch()

    def cancel(self, request_id: str) -> None:
        """Cancel only the named job while its connection lease is still owned."""
        with self._lock:
            if self._queue.cancel(request_id):
                self._write(DatabaseWorkerResponse(request_id=request_id, error="cancelled"))
                return
            active = self._active.get(request_id)
            if active is not None:
                active.cancelled = True
                if active.connection is not None:
                    try:
                        active.connection.cancel()
                    except psycopg.Error:
                        pass

    def close(self) -> None:
        """Drain active work before closing the pool and snapshots."""
        with self._lock:
            self._closing = True
            for request in self._queue.drain():
                self._write(DatabaseWorkerResponse(request_id=request.request_id, error="cancelled"))
            for active in self._active.values():
                active.cancelled = True
                if active.connection is not None:
                    try:
                        active.connection.cancel()
                    except psycopg.Error:
                        pass
        self._executor.shutdown(wait=True, cancel_futures=True)
        self._pool.close()
        self._store.close()

    def _dispatch(self) -> None:
        while len(self._active) < self._max_active:
            request = self._queue.pop_next({active.viewer_key for active in self._active.values()})
            if request is None:
                return
            self._active[request.request_id] = _Active(viewer_key=request.viewer_key)
            future: Future[DatabaseWorkerResponse] = self._executor.submit(self._execute, request)
            future.add_done_callback(partial(self._complete, request))

    def _complete(self, request: DatabaseWorkerRequest, future: Future[DatabaseWorkerResponse]) -> None:
        try:
            response = future.result()
        except Exception:
            response = DatabaseWorkerResponse(
                request_id=request.request_id, error="internal", detail="Reader worker failed"
            )
        with self._lock:
            active = self._active.pop(request.request_id)
            if active.cancelled:
                if request.operation == "run" and isinstance(response.result, dict):
                    result_id = response.result.get("result_id")
                    if isinstance(result_id, str):
                        self._store.remove(request.owner, self._resource_id, result_id)
                response = DatabaseWorkerResponse(request_id=request.request_id, error="cancelled")
            self._dispatch()
        self._write(response)

    def _execute(self, request: DatabaseWorkerRequest) -> DatabaseWorkerResponse:
        try:
            with self._lock:
                if self._active[request.request_id].cancelled:
                    return DatabaseWorkerResponse(request_id=request.request_id, error="cancelled")
            return database_operation_response(request.request_id, lambda: self._operation(request))
        except psycopg.errors.QueryCanceled:
            return DatabaseWorkerResponse(
                request_id=request.request_id, error="timeout", detail="Query deadline exceeded"
            )
        except psycopg.errors.InsufficientPrivilege:
            return DatabaseWorkerResponse(
                request_id=request.request_id, error="access_denied", detail="Reader role cannot access this object"
            )
        except (DatabaseSourceUnavailable, PoolTimeout, TooManyRequests, psycopg.OperationalError):
            return DatabaseWorkerResponse(
                request_id=request.request_id, error="source_unavailable", detail="Database is unavailable"
            )
        except psycopg.Error:
            return DatabaseWorkerResponse(
                request_id=request.request_id, error="source_unavailable", detail="Database read failed"
            )

    def _operation(self, request: DatabaseWorkerRequest) -> DatabaseOperationResult:
        if request.operation == "run":
            assert request.sql is not None and request.rows is not None
            with self._pool.connection() as connection:
                with self._lock:
                    self._active[request.request_id].connection = connection
                try:
                    result_id = materialize_pg_read(
                        connection,
                        request.sql,
                        owner=request.owner,
                        viewer_key=request.viewer_key,
                        resource_id=self._resource_id,
                        store=self._store,
                        first_page=request.rows,
                    )
                finally:
                    with self._lock:
                        self._active[request.request_id].connection = None
            try:
                with self._store.acquire(request.owner, self._resource_id, result_id) as (snapshot, local):
                    block = fetch_snapshot_rows(request.rows, snapshot, connection=local)
            except BaseException:
                self._store.remove(request.owner, self._resource_id, result_id)
                raise
            return QueryRunResult(result_id=result_id, block=block)
        if request.operation == "metadata":
            with self._pool.connection() as connection:
                with self._lock:
                    self._active[request.request_id].connection = connection
                try:
                    return self._metadata(connection)
                finally:
                    with self._lock:
                        self._active[request.request_id].connection = None
        return execute_database_snapshot_operation(
            request, store=self._store, resource_id=self._resource_id, max_export_bytes=self._max_export_bytes
        )

    def _metadata(self, connection: psycopg.Connection[Any]) -> DatabaseCatalog:
        with connection.transaction():
            connection.execute("SET TRANSACTION READ ONLY")
            connection.execute("SET LOCAL statement_timeout = 5000")
            database_name_row = connection.execute("SELECT current_database()").fetchone()
            if database_name_row is None or not isinstance(database_name_row[0], str):
                raise DatabaseSourceUnavailable("Database name is unavailable")
            rows = connection.execute(
                "SELECT c.table_schema, c.table_name, c.column_name, c.data_type, t.table_type "
                "FROM information_schema.columns AS c "
                "JOIN information_schema.tables AS t USING (table_schema, table_name) "
                "WHERE c.table_schema NOT IN ('pg_catalog', 'information_schema') "
                "AND has_table_privilege(format('%I.%I', c.table_schema, c.table_name), 'SELECT') "
                "ORDER BY c.table_schema, c.table_name, c.ordinal_position LIMIT 501"
            ).fetchall()
        if len(rows) > 500:
            raise SqlSnapshotTooLargeError("Metadata exceeds 500 columns")
        return DatabaseCatalog(
            database_name=database_name_row[0],
            columns=tuple(
                DatabaseColumnInfo(
                    schema_name=row[0],
                    table_name=row[1],
                    column_name=row[2],
                    data_type=row[3],
                    relation_kind="view" if row[4] == "VIEW" else "table",
                )
                for row in rows
            ),
        )

    def _write(self, response: DatabaseWorkerResponse) -> None:
        write_database_response(response, max_bytes=self._max_response_bytes, output_lock=self._output_lock)


def serve_pg_worker() -> None:
    """Read startup material and correlated requests from the attached stream."""
    first = sys.stdin.readline()
    if not first:
        return
    try:
        start = DatabaseWorkerStart.model_validate_json(first)
    except ValidationError:
        return
    if start.kind != "postgres" or start.transport == "starrocks_demo":
        return
    engine = PgWorkerEngine(start, DatabaseSnapshotStore(export_directory=Path("/export")))
    serve_database_requests(engine)
