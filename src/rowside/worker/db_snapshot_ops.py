"""Shared DuckDB snapshot query helpers for database workers.

Provides `fetch_database_run_result` and `execute_database_snapshot_operation`
for PostgreSQL and StarRocks engines to serve first-page reads, paging, JSON
views, value pickers, and exports after releasing the remote DB connection.
"""

from rowside.data.db_snapshot import DatabaseSnapshotStore
from rowside.data.snapshot_query import (
    fetch_snapshot_export,
    fetch_snapshot_json_rows,
    fetch_snapshot_rows,
    fetch_snapshot_values,
)
from rowside.domain.query_session import QueryRunResult
from rowside.domain.row_request import RowRequest
from rowside.worker.db_protocol import DatabaseSnapshotResult, DatabaseWorkerRequest


def fetch_database_run_result(
    request: RowRequest,
    *,
    store: DatabaseSnapshotStore,
    owner: str,
    resource_id: str,
    result_id: str,
) -> QueryRunResult:
    """Read the initial `RowBlock` from a published snapshot after releasing the DB connection.

    Removes the snapshot from `store` on any `BaseException` during acquisition
    or reading so failed first-page reads don't leave orphaned snapshots behind.
    """
    try:
        with store.acquire(owner, resource_id, result_id) as (snapshot, local):
            block = fetch_snapshot_rows(request, snapshot, connection=local)
    except BaseException:
        store.remove(owner, resource_id, result_id)
        raise
    return QueryRunResult(result_id=result_id, block=block)


def execute_database_snapshot_operation(
    request: DatabaseWorkerRequest,
    *,
    store: DatabaseSnapshotStore,
    resource_id: str,
    max_export_bytes: int,
) -> DatabaseSnapshotResult:
    """Run `rows`, `json`, `values`, or `export` against `request.owner`'s snapshot.

    All export formats enforce `max_export_bytes`. CSV builds in memory
    (`output_path=None`); Parquet writes to `store.export_path(result_id)` and
    Excel uses that path with a `.xlsx` suffix.
    """
    with store.acquire(request.owner, resource_id, _result_id(request)) as (snapshot, local):
        if request.operation == "rows":
            assert request.page is not None
            return fetch_snapshot_rows(request.page, snapshot, connection=local)
        if request.operation == "json":
            assert request.page is not None
            return fetch_snapshot_json_rows(request.page, snapshot, connection=local)
        if request.operation == "values":
            assert request.values is not None
            return fetch_snapshot_values(request.values.column, snapshot, connection=local)
        assert request.operation == "export" and request.export is not None and request.format is not None
        return fetch_snapshot_export(
            request.format,
            request.export,
            snapshot,
            connection=local,
            output_path=None if request.format == "csv" else store.export_path(snapshot.result_id),
            max_bytes=max_export_bytes,
        )


def _result_id(request: DatabaseWorkerRequest) -> str:
    if request.page is not None:
        return request.page.result_id
    if request.values is not None:
        return request.values.result_id
    assert request.export is not None
    return request.export.result_id
