"""In-container StarRocks worker engine and stdin entrypoint.

Defines `StarRocksWorkerEngine` and `serve_starrocks_worker`. Schedules fair
round-robin StarRocks reads using per-operation PyMySQL connections and serves
paging, JSON, value pickers, and exports from DuckDB snapshots in
`DatabaseSnapshotStore`.
"""

import sys
from concurrent.futures import Future, ThreadPoolExecutor
from dataclasses import dataclass
from functools import partial
from pathlib import Path
from threading import Lock, RLock

import pymysql
from pydantic import ValidationError

from rowside.data.db_snapshot import DatabaseSnapshotStore
from rowside.data.starrocks_connection import connect_starrocks
from rowside.data.starrocks_snapshot import materialize_starrocks_read
from rowside.domain.db_query import (
    DatabaseCatalog,
    DatabaseColumnInfo,
    DatabaseQueryInterruptedError,
    DatabaseSourceUnavailableError,
)
from rowside.domain.query_errors import SqlSnapshotTooLargeError
from rowside.worker.db_execution import database_operation_response
from rowside.worker.db_protocol import (
    DatabaseOperationResult,
    DatabaseWorkerRequest,
    DatabaseWorkerResponse,
    DatabaseWorkerStart,
)
from rowside.worker.db_scheduler import FairRequestQueue
from rowside.worker.db_snapshot_ops import execute_database_snapshot_operation, fetch_database_run_result
from rowside.worker.db_wire import serve_database_requests, write_database_response


@dataclass
class _Active:
    viewer_key: str
    connection: pymysql.connections.Connection | None = None
    cancelled: bool = False


class StarRocksWorkerEngine:
    """Fair-scheduled StarRocks execution engine using per-operation PyMySQL connections.

    Requires `start.kind == "starrocks"` and `transport` in
    `{"starrocks_demo", "verify_full"}` (`ValueError` otherwise). Runs up to
    `pool_max` active jobs (at most one per `viewer_key` via
    `FairRequestQueue`) on a `ThreadPoolExecutor`.

    Opens a fresh connection via `connect_starrocks` (forwarding `connect_host`,
    `connect_port`, and `ca_cert_path` from `start`) for each `run` or
    `metadata` (500-column cap) operation and closes it in `finally`. Snapshot
    operations (`rows`, `json`, `values`, `export`) run against DuckDB without
    contacting StarRocks. Maps `pymysql.OperationalError` and
    `DatabaseSourceUnavailableError` to `"source_unavailable"`, other
    `pymysql.Error` failures to `"invalid_sql"`, and unexpected worker failures
    to `"internal"`.
    """

    def __init__(self, start: DatabaseWorkerStart, store: DatabaseSnapshotStore) -> None:
        """Validate `start` and initialize the executor and fair request queue."""
        if start.kind != "starrocks" or start.transport not in {"starrocks_demo", "verify_full"}:
            raise ValueError("StarRocks worker requires a StarRocks source")
        self._start = start
        self._store = store
        self._max_export_bytes = start.max_export_bytes
        self._max_response_bytes = start.max_response_bytes
        self._executor = ThreadPoolExecutor(max_workers=start.pool_max, thread_name_prefix="starrocks-read")
        self._max_active = start.pool_max
        self._lock = RLock()
        self._output_lock = Lock()
        self._queue = FairRequestQueue()
        self._active: dict[str, _Active] = {}
        self._closing = False

    def submit(self, request: DatabaseWorkerRequest) -> None:
        """Enqueue `request` and dispatch eligible jobs, writing immediate error replies on rejection.

        Writes `error="source_unavailable"` once `close()` has started, or
        `error="capacity"` if the queue is full or `request_id` is already
        active/queued.
        """
        with self._lock:
            if self._closing:
                self._write(DatabaseWorkerResponse(request_id=request.request_id, error="source_unavailable"))
                return
            rejection = self._queue.admit(request, self._active)
            if rejection == "full":
                self._write(DatabaseWorkerResponse(request_id=request.request_id, error="capacity"))
                return
            if rejection == "duplicate":
                self._write(DatabaseWorkerResponse(request_id=request.request_id, error="capacity"))
                return
            self._dispatch()

    def cancel(self, request_id: str) -> None:
        """Cancel a queued job immediately or close the active job's PyMySQL connection.

        If an active `run` finishes after cancellation, removes its newly
        published snapshot before writing `error="cancelled"`.
        """
        with self._lock:
            if self._queue.cancel(request_id):
                self._write(DatabaseWorkerResponse(request_id=request_id, error="cancelled"))
                return
            active = self._active.get(request_id)
            if active is not None:
                active.cancelled = True
                if active.connection is not None:
                    try:
                        active.connection.close()
                    except pymysql.Error:
                        pass

    def close(self) -> None:
        """Reject new jobs, cancel queued and active work, and close executor and snapshots."""
        with self._lock:
            self._closing = True
            for request in self._queue.drain():
                self._write(DatabaseWorkerResponse(request_id=request.request_id, error="cancelled"))
            for active in self._active.values():
                active.cancelled = True
                if active.connection is not None:
                    try:
                        active.connection.close()
                    except pymysql.Error:
                        pass
        self._executor.shutdown(wait=True, cancel_futures=True)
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
                        self._store.remove(request.owner, self._start.resource_id, result_id)
                response = DatabaseWorkerResponse(request_id=request.request_id, error="cancelled")
            self._dispatch()
        self._write(response)

    def _execute(self, request: DatabaseWorkerRequest) -> DatabaseWorkerResponse:
        try:
            with self._lock:
                if self._active[request.request_id].cancelled:
                    return DatabaseWorkerResponse(request_id=request.request_id, error="cancelled")
            return database_operation_response(request.request_id, lambda: self._operation(request))
        except (DatabaseSourceUnavailableError, pymysql.OperationalError):
            return DatabaseWorkerResponse(
                request_id=request.request_id, error="source_unavailable", detail="StarRocks is unavailable"
            )
        except pymysql.Error:
            return DatabaseWorkerResponse(
                request_id=request.request_id, error="invalid_sql", detail="StarRocks read failed"
            )

    def _operation(self, request: DatabaseWorkerRequest) -> DatabaseOperationResult:
        if request.operation in {"run", "metadata"}:
            transport = self._start.transport
            if transport == "isolated_local":
                raise DatabaseSourceUnavailableError("StarRocks reader transport is unavailable")
            connection = connect_starrocks(
                host=self._start.host,
                port=self._start.port,
                database=self._start.database,
                username=self._start.username,
                password=self._start.password.get_secret_value(),
                transport=transport,
                connect_host=self._start.connect_host,
                connect_port=self._start.connect_port,
                ca_cert_path=self._start.ca_cert_path,
            )
            with self._lock:
                active = self._active[request.request_id]
                active.connection = connection
                if active.cancelled:
                    connection.close()
                    raise DatabaseQueryInterruptedError("StarRocks read was cancelled")
            try:
                if request.operation == "metadata":
                    return self._metadata(connection)
                assert request.sql is not None and request.rows is not None
                result_id = materialize_starrocks_read(
                    connection,
                    request.sql,
                    database=self._start.database,
                    owner=request.owner,
                    viewer_key=request.viewer_key,
                    resource_id=self._start.resource_id,
                    store=self._store,
                    first_page=request.rows,
                )
            finally:
                with self._lock:
                    active.connection = None
                connection.close()
            return fetch_database_run_result(
                request.rows,
                store=self._store,
                owner=request.owner,
                resource_id=self._start.resource_id,
                result_id=result_id,
            )
        return execute_database_snapshot_operation(
            request,
            store=self._store,
            resource_id=self._start.resource_id,
            max_export_bytes=self._max_export_bytes,
        )

    def _metadata(self, connection: pymysql.connections.Connection) -> DatabaseCatalog:
        with connection.cursor() as cursor:
            cursor.execute(
                "SELECT c.TABLE_NAME, c.COLUMN_NAME, c.DATA_TYPE, t.TABLE_TYPE "
                "FROM information_schema.columns AS c "
                "JOIN information_schema.tables AS t "
                "ON c.TABLE_SCHEMA = t.TABLE_SCHEMA AND c.TABLE_NAME = t.TABLE_NAME "
                "WHERE c.TABLE_SCHEMA = %s AND t.TABLE_CATALOG = 'def' "
                "ORDER BY c.TABLE_NAME, c.ORDINAL_POSITION LIMIT 501",
                (self._start.database,),
            )
            rows = cursor.fetchall()
        if len(rows) > 500:
            raise SqlSnapshotTooLargeError("Metadata exceeds 500 columns")
        return DatabaseCatalog(
            database_name=self._start.database,
            columns=tuple(
                DatabaseColumnInfo(
                    schema_name=self._start.database,
                    table_name=row[0],
                    column_name=row[1],
                    data_type=row[2],
                    relation_kind="view" if row[3] in {"VIEW", "MATERIALIZED VIEW"} else "table",
                )
                for row in rows
            ),
        )

    def _write(self, response: DatabaseWorkerResponse) -> None:
        write_database_response(response, max_bytes=self._max_response_bytes, output_lock=self._output_lock)


def serve_starrocks_worker() -> None:
    """Read `DatabaseWorkerStart` from stdin, probe StarRocks connectivity, and serve requests.

    Forwards `connect_host`, `connect_port`, and `ca_cert_path` from `start` to
    the startup `connect_starrocks` probe. Returns without emitting `READY` if
    stdin is empty, startup JSON fails validation, `start` is not a supported
    StarRocks configuration, or the probe raises
    `DatabaseSourceUnavailableError`.
    """
    first = sys.stdin.readline()
    if not first:
        return
    try:
        start = DatabaseWorkerStart.model_validate_json(first)
    except ValidationError:
        return
    if start.kind != "starrocks" or start.transport not in {"starrocks_demo", "verify_full"}:
        return
    transport = start.transport
    if transport == "isolated_local":
        return
    try:
        probe = connect_starrocks(
            host=start.host,
            port=start.port,
            database=start.database,
            username=start.username,
            password=start.password.get_secret_value(),
            transport=transport,
            connect_host=start.connect_host,
            connect_port=start.connect_port,
            ca_cert_path=start.ca_cert_path,
        )
    except DatabaseSourceUnavailableError:
        return
    probe.close()
    engine = StarRocksWorkerEngine(start, DatabaseSnapshotStore(export_directory=Path("/export")))
    serve_database_requests(engine)
