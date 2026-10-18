"""Answer typed requests from one assigned file source."""

import sys
from contextlib import nullcontext
from pathlib import Path
from typing import assert_never

import duckdb
from pydantic import BaseModel, TypeAdapter

from slack_parquet_viewer.data.duckdb_connection import open_restricted_source_connection
from slack_parquet_viewer.data.excel.reader import ExcelReader, open_excel_reader
from slack_parquet_viewer.data.file_reader import read_file_relation
from slack_parquet_viewer.data.row_display import MAX_DISPLAY_COLUMNS, columns_for_relation
from slack_parquet_viewer.data.snapshot_query import (
    fetch_snapshot_csv,
    fetch_snapshot_json_rows,
    fetch_snapshot_parquet,
    fetch_snapshot_rows,
    fetch_snapshot_values,
    fetch_snapshot_xlsx,
)
from slack_parquet_viewer.data.sql_snapshot import SqlSnapshotCache
from slack_parquet_viewer.domain.excel_export import ExcelExportError
from slack_parquet_viewer.domain.query_errors import (
    InvalidSqlError,
    RowBlockTooLargeError,
    SqlSnapshotTooLargeError,
    UnknownSqlSnapshotError,
)
from slack_parquet_viewer.domain.query_session import QueryApplyResult, QueryRunResult
from slack_parquet_viewer.domain.schema import Column, ResultSchema
from slack_parquet_viewer.domain.source_reader import XlsxReader
from slack_parquet_viewer.domain.workbook import WorkbookError
from slack_parquet_viewer.domain.worker_limits import WorkerLimits
from slack_parquet_viewer.worker.protocol import (
    MAX_RESPONSE_BYTES,
    WorkerErrorResponse,
    WorkerQueryApplyRequest,
    WorkerQueryRunRequest,
    WorkerRequest,
    WorkerSchemaRequest,
    WorkerSnapshotExportRequest,
    WorkerSnapshotJsonRequest,
    WorkerSnapshotRowsRequest,
    WorkerSnapshotValuesRequest,
    WorkerStart,
    WorkerValuesResponse,
    WorkerWorkbookCatalogRequest,
    WorkerWorkbookImportRequest,
    WorkerWorkbookInspectRequest,
    WorkerWorkbookPreviewRequest,
)

_REQUEST_ADAPTER: TypeAdapter[WorkerRequest] = TypeAdapter(WorkerRequest)


def serve(start: WorkerStart) -> None:
    """Answer requests after the caller has applied its isolation policy.

    Args:
        start: Assigned source and private scratch directory.
    """
    source = start.source
    export_path = start.export_directory / "query-result.parquet"
    connection = open_restricted_source_connection(
        source.path,
        temp_directory=start.scratch_directory / "duckdb-spill",
        export_path=export_path,
        memory_limit=start.limits.duckdb_memory_limit,
        temp_limit=start.limits.duckdb_temp_limit,
    )
    workbook: ExcelReader | None = None
    try:
        columns: tuple[Column, ...] = ()
        if isinstance(source.reader, XlsxReader):
            workbook = open_excel_reader(source.path, connection)
        else:
            relation = read_file_relation(source.path, source.reader, connection=connection)
            relation.create_view("data", replace=True)
            columns = columns_for_relation(relation)
        snapshots = SqlSnapshotCache(connection)
    except (duckdb.Error, WorkbookError):
        sys.stdout.buffer.write(WorkerErrorResponse(code="invalid_source").model_dump_json().encode("utf-8") + b"\n")
        sys.stdout.buffer.flush()
        connection.close()
        return
    except BaseException:
        connection.close()
        raise
    try:
        sys.stdout.buffer.write(b"READY\n")
        sys.stdout.buffer.flush()
        for line in sys.stdin.buffer:
            command = _REQUEST_ADAPTER.validate_json(line)
            try:
                response = _answer_command(
                    command,
                    snapshots,
                    columns,
                    connection=connection,
                    export_path=export_path,
                    limits=start.limits,
                    workbook=workbook,
                )
            except WorkbookError as error:
                response = (
                    WorkerErrorResponse(code="invalid_workbook", workbook_failure=error.failure)
                    .model_dump_json()
                    .encode("utf-8")
                )
            except ExcelExportError as error:
                response = (
                    WorkerErrorResponse(code="invalid_export", detail=error.reason.value)
                    .model_dump_json()
                    .encode("utf-8")
                )
            except InvalidSqlError as error:
                response = WorkerErrorResponse(code="invalid_sql", detail=str(error)).model_dump_json().encode("utf-8")
            except SqlSnapshotTooLargeError as error:
                response = (
                    WorkerErrorResponse(code="result_too_large", detail=str(error)).model_dump_json().encode("utf-8")
                )
            except UnknownSqlSnapshotError as error:
                response = (
                    WorkerErrorResponse(code="unknown_result", detail=str(error)).model_dump_json().encode("utf-8")
                )
            except RowBlockTooLargeError:
                response = WorkerErrorResponse(code="response_too_large").model_dump_json().encode("utf-8")
            sys.stdout.buffer.write(response + b"\n")
            sys.stdout.buffer.flush()
    finally:
        try:
            snapshots.close()
        finally:
            try:
                if workbook is not None:
                    workbook.close()
            finally:
                connection.close()


def _answer_command(
    command: WorkerRequest,
    snapshots: SqlSnapshotCache,
    columns: tuple[Column, ...],
    *,
    connection: duckdb.DuckDBPyConnection,
    export_path: Path,
    limits: WorkerLimits,
    workbook: ExcelReader | None = None,
) -> bytes:
    """Dispatch a request and encode its bounded response before publishing a snapshot."""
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
        if workbook is None:
            raise WorkbookError("invalid_selection", "This file is not an Excel workbook")
        if isinstance(command, WorkerWorkbookCatalogRequest):
            result = workbook.catalog()
        elif isinstance(command, WorkerWorkbookPreviewRequest):
            result = workbook.preview(command.request)
        elif isinstance(command, WorkerWorkbookInspectRequest):
            result = workbook.inspect(command.request)
        else:
            result = workbook.materialize(command.request)
        return _encode_response(result, 1024 * 1024)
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
                return _encode_response(result, MAX_RESPONSE_BYTES)
    if isinstance(command, WorkerQueryRunRequest):
        if workbook is not None:
            workbook.bind(command.request.dataset_id)
        with snapshots.stage(command.request.sql) as snapshot:
            result = QueryRunResult(
                result_id=snapshot.result_id,
                block=fetch_snapshot_rows(command.request, snapshot, connection=connection),
            )
            return _encode_response(result, MAX_RESPONSE_BYTES)
    if isinstance(command, WorkerSnapshotRowsRequest):
        snapshot = snapshots.get(command.request.result_id)
        result = fetch_snapshot_rows(command.request, snapshot, connection=connection)
    elif isinstance(command, WorkerSnapshotJsonRequest):
        snapshot = snapshots.get(command.request.result_id)
        result = fetch_snapshot_json_rows(command.request, snapshot, connection=connection)
    elif isinstance(command, WorkerSnapshotExportRequest):
        snapshot = snapshots.get(command.request.result_id)
        if command.format == "csv":
            result = fetch_snapshot_csv(
                command.request, snapshot, connection=connection, max_bytes=limits.max_export_bytes
            )
        elif command.format == "parquet":
            result = fetch_snapshot_parquet(
                command.request,
                snapshot,
                connection=connection,
                output_path=export_path,
                max_bytes=limits.max_export_bytes,
            )
        elif command.format == "xlsx":
            result = fetch_snapshot_xlsx(
                command.request,
                snapshot,
                connection=connection,
                output_path=export_path.with_suffix(".xlsx"),
                max_bytes=limits.max_export_bytes,
            )
        else:
            assert_never(command.format)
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
    return _encode_response(result, response_limit)


def _encode_response(result: BaseModel, max_bytes: int) -> bytes:
    """Encode a response and reject it if the wire output exceeds its byte limit."""
    response = result.model_dump_json().encode("utf-8")
    if len(response) > max_bytes:
        raise RowBlockTooLargeError("Worker response exceeds the output limit")
    return response
