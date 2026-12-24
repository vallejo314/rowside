"""In-container file-worker command dispatch and response size caps.

Provides `answer_command`, `FileCommandContext`, and
`MAX_WORKBOOK_RESPONSE_BYTES` (1 MiB). Routes validated `WorkerRequest`
messages to DuckDB snapshots or `ExcelReader` and enforces per-operation wire
size limits.
"""

from contextlib import nullcontext
from dataclasses import dataclass
from pathlib import Path
from typing import assert_never

import duckdb
from pydantic import BaseModel

from rowside.data.excel.reader import ExcelReader
from rowside.data.row_display import MAX_DISPLAY_COLUMNS
from rowside.data.snapshot_query import (
    fetch_snapshot_export,
    fetch_snapshot_json_rows,
    fetch_snapshot_rows,
    fetch_snapshot_values,
)
from rowside.data.sql_snapshot import SqlSnapshotCache
from rowside.domain.query_errors import RowBlockTooLargeError
from rowside.domain.query_session import QueryApplyResult, QueryRunResult
from rowside.domain.schema import Column, ResultSchema
from rowside.domain.workbook import WorkbookCatalog, WorkbookDataset, WorkbookError, WorkbookInspection, WorkbookPreview
from rowside.domain.worker_limits import WorkerLimits
from rowside.worker.container.wire import encode_response
from rowside.worker.protocol import (
    MAX_RESPONSE_BYTES,
    WorkerQueryApplyRequest,
    WorkerQueryRunRequest,
    WorkerRequest,
    WorkerSchemaRequest,
    WorkerSnapshotExportRequest,
    WorkerSnapshotJsonRequest,
    WorkerSnapshotRowsRequest,
    WorkerSnapshotValuesRequest,
    WorkerValuesResponse,
    WorkerWorkbookCatalogRequest,
    WorkerWorkbookImportRequest,
    WorkerWorkbookInspectRequest,
    WorkerWorkbookPreviewRequest,
)

MAX_WORKBOOK_RESPONSE_BYTES = 1024 * 1024
type _WorkbookCommand = (
    WorkerWorkbookCatalogRequest
    | WorkerWorkbookPreviewRequest
    | WorkerWorkbookImportRequest
    | WorkerWorkbookInspectRequest
)


@dataclass(frozen=True)
class FileCommandContext:
    """Hold source handles, paths, and limits; `serve()` owns cleanup of the live handles."""

    snapshots: SqlSnapshotCache
    columns: tuple[Column, ...]
    connection: duckdb.DuckDBPyConnection
    export_path: Path
    limits: WorkerLimits
    workbook: ExcelReader | None = None


def answer_command(command: WorkerRequest, context: FileCommandContext) -> bytes:
    """Execute one file-worker command and encode its response within its byte cap.

    Response size limits: `MAX_WORKBOOK_RESPONSE_BYTES` (1 MiB) for workbook
    catalog/preview/inspect/import, `context.limits.max_response_bytes` for
    exports, and `MAX_RESPONSE_BYTES` for all other commands.

    `WorkerQueryRunRequest` and `WorkerQueryApplyRequest` encode inside their
    staging contexts (`snapshots.stage` and, for workbooks, `workbook.stage`)
    so encoding or size failures roll back without publishing a new snapshot or
    dataset. Raises `WorkbookError` when workbook commands or selections don't
    match the open source, and `RowBlockTooLargeError` if `schema` exceeds
    `MAX_DISPLAY_COLUMNS` or any encoded response exceeds its byte cap.
    """
    snapshots = context.snapshots
    columns = context.columns
    connection = context.connection
    export_path = context.export_path
    limits = context.limits
    workbook = context.workbook
    result: BaseModel
    if isinstance(
        command,
        (
            WorkerWorkbookCatalogRequest,
            WorkerWorkbookPreviewRequest,
            WorkerWorkbookImportRequest,
            WorkerWorkbookInspectRequest,
        ),
    ):
        return encode_response(_workbook_result(command, workbook), MAX_WORKBOOK_RESPONSE_BYTES)
    if isinstance(command, WorkerQueryApplyRequest):
        selection = command.request.workbook
        if (workbook is None) != (selection is None):
            raise WorkbookError("invalid_selection", "Workbook views require a Table or cell range; other files do not")
        staged = workbook.stage(selection) if workbook is not None and selection is not None else nullcontext(None)
        with staged as dataset:
            if workbook is not None and dataset is not None:
                workbook.bind(dataset.dataset_id)
            with snapshots.stage(command.request.sql) as snapshot:
                result = QueryApplyResult(
                    result_id=snapshot.result_id,
                    block=fetch_snapshot_rows(command.request, snapshot, connection=connection),
                    dataset=dataset,
                )
                return encode_response(result, MAX_RESPONSE_BYTES)
    if isinstance(command, WorkerQueryRunRequest):
        if workbook is not None:
            workbook.bind(command.request.dataset_id)
        with snapshots.stage(command.request.sql) as snapshot:
            result = QueryRunResult(
                result_id=snapshot.result_id,
                block=fetch_snapshot_rows(command.request, snapshot, connection=connection),
            )
            return encode_response(result, MAX_RESPONSE_BYTES)
    if isinstance(command, WorkerSnapshotRowsRequest):
        snapshot = snapshots.get(command.request.result_id)
        result = fetch_snapshot_rows(command.request, snapshot, connection=connection)
    elif isinstance(command, WorkerSnapshotJsonRequest):
        snapshot = snapshots.get(command.request.result_id)
        result = fetch_snapshot_json_rows(command.request, snapshot, connection=connection)
    elif isinstance(command, WorkerSnapshotExportRequest):
        snapshot = snapshots.get(command.request.result_id)
        result = fetch_snapshot_export(
            command.format,
            command.request,
            snapshot,
            connection=connection,
            output_path=export_path,
            max_bytes=limits.max_export_bytes,
        )
    elif isinstance(command, WorkerSnapshotValuesRequest):
        snapshot = snapshots.get(command.request.result_id)
        result = WorkerValuesResponse(
            result=fetch_snapshot_values(command.request.column, snapshot, connection=connection)
        )
    elif isinstance(command, WorkerSchemaRequest):
        if workbook is not None:
            columns = workbook.bind(command.dataset_id).columns
        if len(columns) > MAX_DISPLAY_COLUMNS:
            raise RowBlockTooLargeError("Source has too many columns")
        result = ResultSchema(columns=columns)
    else:
        assert_never(command)
    response_limit = (
        limits.max_response_bytes if isinstance(command, WorkerSnapshotExportRequest) else MAX_RESPONSE_BYTES
    )
    return encode_response(result, response_limit)


def _workbook_result(
    command: _WorkbookCommand, workbook: ExcelReader | None
) -> WorkbookCatalog | WorkbookPreview | WorkbookInspection | WorkbookDataset:
    """Resolve a workbook command before applying the shared metadata response limit."""
    if workbook is None:
        raise WorkbookError("invalid_selection", "This file is not an Excel workbook")
    if isinstance(command, WorkerWorkbookCatalogRequest):
        return workbook.catalog()
    if isinstance(command, WorkerWorkbookPreviewRequest):
        return workbook.preview(command.request)
    if isinstance(command, WorkerWorkbookInspectRequest):
        return workbook.inspect(command.request)
    return workbook.materialize(command.request)
