"""Schedule bounded StarRocks reads and serve shared snapshot operations."""

import json
import sys
from collections import deque
from concurrent.futures import Future, ThreadPoolExecutor
from dataclasses import dataclass
from functools import partial
from pathlib import Path
from threading import Lock, RLock
from typing import Any

import pymysql
from pydantic import ValidationError

from rowside.data.db_snapshot import DatabaseSnapshotStore
from rowside.data.snapshot_query import fetch_snapshot_rows
from rowside.data.starrocks_connection import connect_starrocks
from rowside.data.starrocks_snapshot import materialize_starrocks_read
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
from rowside.worker.db_snapshot_ops import execute_database_snapshot_operation
from rowside.worker.pg_protocol import PgWorkerCancel, PgWorkerRequest, PgWorkerResponse, PgWorkerStart

MAX_PENDING_REQUESTS = 40
MAX_PENDING_PER_VIEWER = 2


@dataclass
class _Active:
    viewer_key: str
    connection: pymysql.connections.Connection | None = None
    cancelled: bool = False


class StarRocksWorkerEngine:
    """Schedule reads fairly against one configured StarRocks database."""

    def __init__(self, start: PgWorkerStart, store: DatabaseSnapshotStore) -> None:
        """Keep source credentials inside the resource worker."""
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
        self._pending: dict[str, deque[PgWorkerRequest]] = {}
        self._turns: deque[str] = deque()
        self._active: dict[str, _Active] = {}
        self._closing = False

    def submit(self, request: PgWorkerRequest) -> None:
        """Limit pending requests per viewer and schedule them fairly."""
        with self._lock:
            if self._closing:
                self._write(PgWorkerResponse(request_id=request.request_id, error="source_unavailable"))
                return
            queued = sum(len(queue) for queue in self._pending.values())
            queue = self._pending.get(request.viewer_key)
            if queued >= MAX_PENDING_REQUESTS or (queue is not None and len(queue) >= MAX_PENDING_PER_VIEWER):
                self._write(PgWorkerResponse(request_id=request.request_id, error="capacity"))
                return
            if request.request_id in self._active or any(
                request.request_id == pending.request_id for items in self._pending.values() for pending in items
            ):
                self._write(PgWorkerResponse(request_id=request.request_id, error="capacity"))
                return
            if queue is None:
                queue = deque()
                self._pending[request.viewer_key] = queue
                self._turns.append(request.viewer_key)
            queue.append(request)
            self._dispatch()

    def cancel(self, request_id: str) -> None:
        """Cancel a queued job or close the active job's connection."""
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
                        active.connection.close()
                    except pymysql.Error:
                        pass

    def close(self) -> None:
        """Reject new jobs and release connections and snapshots."""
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
                        active.connection.close()
                    except pymysql.Error:
                        pass
        self._executor.shutdown(wait=True, cancel_futures=True)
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
                        self._store.remove(request.owner, self._start.resource_id, result_id)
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
        except (SqlSnapshotTooLargeError, RowBlockTooLargeError, ExcelExportError):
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
        except (DatabaseSourceUnavailable, pymysql.OperationalError):
            return PgWorkerResponse(
                request_id=request.request_id, error="source_unavailable", detail="StarRocks is unavailable"
            )
        except pymysql.Error:
            return PgWorkerResponse(request_id=request.request_id, error="invalid_sql", detail="StarRocks read failed")

    def _operation(self, request: PgWorkerRequest) -> Any:
        if request.operation in {"run", "metadata"}:
            transport = self._start.transport
            if transport == "isolated_local":
                raise DatabaseSourceUnavailable("StarRocks reader transport is unavailable")
            connection = connect_starrocks(
                host=self._start.host,
                port=self._start.port,
                database=self._start.database,
                username=self._start.username,
                password=self._start.password.get_secret_value(),
                transport=transport,
            )
            with self._lock:
                active = self._active[request.request_id]
                active.connection = connection
                if active.cancelled:
                    connection.close()
                    raise DatabaseQueryInterrupted("StarRocks read was cancelled")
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
            try:
                with self._store.acquire(request.owner, self._start.resource_id, result_id) as (snapshot, local):
                    block = fetch_snapshot_rows(request.rows, snapshot, connection=local)
            except BaseException:
                self._store.remove(request.owner, self._start.resource_id, result_id)
                raise
            return QueryRunResult(result_id=result_id, block=block)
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

    def _write(self, response: PgWorkerResponse) -> None:
        payload = response.model_dump_json()
        if len(payload.encode("utf-8")) > self._max_response_bytes:
            payload = PgWorkerResponse(request_id=response.request_id, error="result_too_large").model_dump_json()
        with self._output_lock:
            sys.stdout.write(payload + "\n")
            sys.stdout.flush()


def serve_starrocks_worker() -> None:
    """Read startup material and correlated requests from the attached stream."""
    first = sys.stdin.readline()
    if not first:
        return
    try:
        start = PgWorkerStart.model_validate_json(first)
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
        )
    except DatabaseSourceUnavailable:
        return
    probe.close()
    engine = StarRocksWorkerEngine(start, DatabaseSnapshotStore(export_directory=Path("/export")))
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
