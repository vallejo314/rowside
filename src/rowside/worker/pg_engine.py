"""Schedule fair PostgreSQL reads inside one resource worker."""

import json
import sys
from collections import deque
from concurrent.futures import Future, ThreadPoolExecutor
from dataclasses import dataclass
from functools import partial
from pathlib import Path
from threading import Lock, RLock
from typing import Any

import psycopg
from psycopg_pool import ConnectionPool, PoolTimeout, TooManyRequests
from pydantic import ValidationError

from rowside.data.pg_query import materialize_pg_read
from rowside.data.pg_snapshot import PgSnapshotStore
from rowside.data.snapshot_query import (
    fetch_snapshot_csv,
    fetch_snapshot_json_rows,
    fetch_snapshot_parquet,
    fetch_snapshot_rows,
    fetch_snapshot_values,
    fetch_snapshot_xlsx,
)
from rowside.domain.db_query import (
    DatabaseAccessDenied,
    DatabaseCatalog,
    DatabaseColumnInfo,
    DatabaseQueryInterrupted,
    DatabaseSourceUnavailable,
)
from rowside.domain.excel_export import ExcelExportError
from rowside.domain.query_errors import (
    InvalidSqlError,
    RowBlockTooLargeError,
    SqlSnapshotTooLargeError,
    UnknownSqlSnapshotError,
)
from rowside.domain.query_session import QueryRunResult
from rowside.worker.pg_protocol import PgWorkerCancel, PgWorkerRequest, PgWorkerResponse, PgWorkerStart

MAX_PENDING_REQUESTS = 40
MAX_PENDING_PER_VIEWER = 2


@dataclass
class _Active:
    viewer_key: str
    connection: psycopg.Connection[Any] | None = None
    cancelled: bool = False


class PgWorkerEngine:
    """Share a small pool and admit one active job per viewer in round-robin order."""

    def __init__(self, start: PgWorkerStart, store: PgSnapshotStore) -> None:
        """Open a low-idle pool for the worker's single configured source."""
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
        self._pending: dict[str, deque[PgWorkerRequest]] = {}
        self._turns: deque[str] = deque()
        self._active: dict[str, _Active] = {}
        self._closing = False

    def submit(self, request: PgWorkerRequest) -> None:
        """Queue a bounded request and dispatch fairly across viewers."""
        with self._lock:
            if self._closing:
                self._write(PgWorkerResponse(request_id=request.request_id, error="source_unavailable"))
                return
            queued = sum(len(queue) for queue in self._pending.values())
            queue = self._pending.get(request.viewer_key)
            if queued >= MAX_PENDING_REQUESTS or (queue is not None and len(queue) >= MAX_PENDING_PER_VIEWER):
                self._write(
                    PgWorkerResponse(request_id=request.request_id, error="capacity", detail="Reader queue is full")
                )
                return
            if request.request_id in self._active or any(
                request.request_id == pending.request_id for items in self._pending.values() for pending in items
            ):
                self._write(
                    PgWorkerResponse(request_id=request.request_id, error="capacity", detail="Duplicate request")
                )
                return
            if queue is None:
                queue = deque()
                self._pending[request.viewer_key] = queue
                self._turns.append(request.viewer_key)
            queue.append(request)
            self._dispatch()

    def cancel(self, request_id: str) -> None:
        """Cancel only the named job while its connection lease is still owned."""
        with self._lock:
            for viewer_key, queue in tuple(self._pending.items()):
                for request in tuple(queue):
                    if request.request_id == request_id:
                        queue.remove(request)
                        if not queue:
                            del self._pending[viewer_key]
                            self._turns.remove(viewer_key)
                        self._write(PgWorkerResponse(request_id=request_id, error="cancelled"))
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
            for queue in self._pending.values():
                for request in queue:
                    self._write(PgWorkerResponse(request_id=request.request_id, error="cancelled"))
            self._pending.clear()
            self._turns.clear()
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
        while len(self._active) < self._max_active and self._turns:
            selected: str | None = None
            for _ in range(len(self._turns)):
                viewer_key = self._turns[0]
                self._turns.rotate(-1)
                if all(active.viewer_key != viewer_key for active in self._active.values()):
                    selected = viewer_key
                    break
            if selected is None:
                return
            queue = self._pending[selected]
            request = queue.popleft()
            if not queue:
                del self._pending[selected]
                self._turns.remove(selected)
            self._active[request.request_id] = _Active(viewer_key=selected)
            future: Future[PgWorkerResponse] = self._executor.submit(self._execute, request)
            future.add_done_callback(partial(self._complete, request))

    def _complete(self, request: PgWorkerRequest, future: Future[PgWorkerResponse]) -> None:
        try:
            response = future.result()
        except Exception:
            response = PgWorkerResponse(request_id=request.request_id, error="internal", detail="Reader worker failed")
        with self._lock:
            active = self._active.pop(request.request_id)
            if active.cancelled:
                if request.operation == "run" and isinstance(response.result, dict):
                    result_id = response.result.get("result_id")
                    if isinstance(result_id, str):
                        self._store.remove(request.owner, self._resource_id, result_id)
                response = PgWorkerResponse(request_id=request.request_id, error="cancelled")
            self._dispatch()
        self._write(response)

    def _execute(self, request: PgWorkerRequest) -> PgWorkerResponse:
        try:
            with self._lock:
                if self._active[request.request_id].cancelled:
                    return PgWorkerResponse(request_id=request.request_id, error="cancelled")
            result = self._operation(request)
            return PgWorkerResponse(request_id=request.request_id, result=result.model_dump(mode="json"))
        except InvalidSqlError:
            return PgWorkerResponse(
                request_id=request.request_id, error="invalid_sql", detail="Query is invalid or disallowed"
            )
        except (SqlSnapshotTooLargeError, RowBlockTooLargeError):
            return PgWorkerResponse(
                request_id=request.request_id, error="result_too_large", detail="Result exceeds a reader limit"
            )
        except UnknownSqlSnapshotError:
            return PgWorkerResponse(
                request_id=request.request_id, error="expired_result", detail="Result expired; run the query again"
            )
        except DatabaseAccessDenied:
            return PgWorkerResponse(
                request_id=request.request_id, error="access_denied", detail="Reader role cannot access this object"
            )
        except DatabaseQueryInterrupted:
            return PgWorkerResponse(request_id=request.request_id, error="timeout", detail="Query deadline exceeded")
        except psycopg.errors.QueryCanceled:
            return PgWorkerResponse(request_id=request.request_id, error="timeout", detail="Query deadline exceeded")
        except psycopg.errors.InsufficientPrivilege:
            return PgWorkerResponse(
                request_id=request.request_id, error="access_denied", detail="Reader role cannot access this object"
            )
        except ExcelExportError:
            return PgWorkerResponse(
                request_id=request.request_id, error="result_too_large", detail="Export exceeds a reader limit"
            )
        except (DatabaseSourceUnavailable, PoolTimeout, TooManyRequests, psycopg.OperationalError):
            return PgWorkerResponse(
                request_id=request.request_id, error="source_unavailable", detail="Database is unavailable"
            )
        except psycopg.Error:
            return PgWorkerResponse(
                request_id=request.request_id, error="source_unavailable", detail="Database read failed"
            )

    def _operation(self, request: PgWorkerRequest) -> Any:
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
        with self._store.acquire(request.owner, self._resource_id, _result_id(request)) as (snapshot, local):
            if request.operation == "rows":
                assert request.page is not None
                return fetch_snapshot_rows(request.page, snapshot, connection=local)
            if request.operation == "json":
                assert request.page is not None
                return fetch_snapshot_json_rows(request.page, snapshot, connection=local)
            if request.operation == "values":
                assert request.values is not None
                return fetch_snapshot_values(request.values.column, snapshot, connection=local)
            assert request.export is not None and request.format is not None
            if request.format == "csv":
                return fetch_snapshot_csv(request.export, snapshot, connection=local, max_bytes=self._max_export_bytes)
            if request.format == "parquet":
                return fetch_snapshot_parquet(
                    request.export,
                    snapshot,
                    connection=local,
                    output_path=self._store.export_path(snapshot.result_id),
                    max_bytes=self._max_export_bytes,
                )
            return fetch_snapshot_xlsx(
                request.export,
                snapshot,
                connection=local,
                output_path=self._store.export_path(snapshot.result_id).with_suffix(".xlsx"),
                max_bytes=self._max_export_bytes,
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

    def _write(self, response: PgWorkerResponse) -> None:
        payload = response.model_dump_json()
        if len(payload.encode("utf-8")) > self._max_response_bytes:
            payload = PgWorkerResponse(request_id=response.request_id, error="result_too_large").model_dump_json()
        with self._output_lock:
            sys.stdout.write(payload + "\n")
            sys.stdout.flush()


def serve_pg_worker() -> None:
    """Read startup material and correlated requests from the attached stream."""
    first = sys.stdin.readline()
    if not first:
        return
    try:
        start = PgWorkerStart.model_validate_json(first)
    except ValidationError:
        return
    engine = PgWorkerEngine(start, PgSnapshotStore(export_directory=Path("/export")))
    sys.stdout.write("READY\n")
    sys.stdout.flush()
    try:
        for line in sys.stdin:
            try:
                message = json.loads(line)
                if "cancel_request_id" in message:
                    engine.cancel(PgWorkerCancel.model_validate(message).cancel_request_id)
                else:
                    engine.submit(PgWorkerRequest.model_validate(message))
            except (ValueError, ValidationError):
                continue
    finally:
        engine.close()


def _result_id(request: PgWorkerRequest) -> str:
    if request.page is not None:
        return request.page.result_id
    if request.values is not None:
        return request.values.result_id
    assert request.export is not None
    return request.export.result_id
