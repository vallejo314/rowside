"""Serve owned database snapshots after a source connection is released."""

from rowside.data.db_snapshot import DatabaseSnapshotStore
from rowside.data.snapshot_query import (
    fetch_snapshot_csv,
    fetch_snapshot_json_rows,
    fetch_snapshot_parquet,
    fetch_snapshot_rows,
    fetch_snapshot_values,
    fetch_snapshot_xlsx,
)
from rowside.domain.query_session import SnapshotExportResult, SnapshotJsonPage
from rowside.domain.row_block import RowBlock
from rowside.domain.string_filter import ValueOptionsResult
from rowside.worker.db_protocol import DatabaseWorkerRequest


def execute_database_snapshot_operation(
    request: DatabaseWorkerRequest,
    *,
    store: DatabaseSnapshotStore,
    resource_id: str,
    max_export_bytes: int,
) -> RowBlock | SnapshotJsonPage | SnapshotExportResult | ValueOptionsResult:
    """Apply paging, JSON, values, or export to the caller's frozen result."""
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
        if request.format == "csv":
            return fetch_snapshot_csv(request.export, snapshot, connection=local, max_bytes=max_export_bytes)
        if request.format == "parquet":
            return fetch_snapshot_parquet(
                request.export,
                snapshot,
                connection=local,
                output_path=store.export_path(snapshot.result_id),
                max_bytes=max_export_bytes,
            )
        return fetch_snapshot_xlsx(
            request.export,
            snapshot,
            connection=local,
            output_path=store.export_path(snapshot.result_id).with_suffix(".xlsx"),
            max_bytes=max_export_bytes,
        )


def _result_id(request: DatabaseWorkerRequest) -> str:
    if request.page is not None:
        return request.page.result_id
    if request.values is not None:
        return request.values.result_id
    assert request.export is not None
    return request.export.result_id
