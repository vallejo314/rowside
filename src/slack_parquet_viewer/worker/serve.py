"""Answer typed requests from one assigned file source."""

import sys
from typing import assert_never

import duckdb
from pydantic import BaseModel, TypeAdapter

from slack_parquet_viewer.data.duckdb_connection import open_restricted_source_connection
from slack_parquet_viewer.data.file_reader import read_file_relation
from slack_parquet_viewer.data.row_display import MAX_DISPLAY_COLUMNS, RowBlockTooLargeError, columns_for_relation
from slack_parquet_viewer.data.snapshot_query import (
    fetch_snapshot_csv,
    fetch_snapshot_json_rows,
    fetch_snapshot_parquet,
    fetch_snapshot_rows,
    fetch_snapshot_values,
)
from slack_parquet_viewer.data.sql_query import InvalidSqlError
from slack_parquet_viewer.data.sql_snapshot import SqlSnapshotCache, SqlSnapshotTooLargeError, UnknownSqlSnapshotError
from slack_parquet_viewer.domain.query_session import QueryRunResult
from slack_parquet_viewer.domain.schema import ResultSchema
from slack_parquet_viewer.worker.protocol import (
    MAX_RESPONSE_BYTES,
    RowWorkerStart,
    WorkerErrorResponse,
    WorkerQueryRunRequest,
    WorkerRequest,
    WorkerSchemaRequest,
    WorkerSnapshotExportRequest,
    WorkerSnapshotJsonRequest,
    WorkerSnapshotRowsRequest,
    WorkerSnapshotValuesRequest,
    WorkerValuesResponse,
)

_REQUEST_ADAPTER: TypeAdapter[WorkerRequest] = TypeAdapter(WorkerRequest)


def serve(start: RowWorkerStart) -> None:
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
    try:
        relation = read_file_relation(source.path, source.reader, connection=connection)
        relation.create_view("data", replace=True)
        columns = columns_for_relation(relation)
        snapshots = SqlSnapshotCache(connection)
    except duckdb.Error:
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
                result: BaseModel
                if isinstance(command, WorkerQueryRunRequest):
                    snapshot = snapshots.create(command.request.sql)
                    result = QueryRunResult(
                        result_id=snapshot.result_id,
                        block=fetch_snapshot_rows(command.request, snapshot, connection=connection),
                    )
                elif isinstance(command, WorkerSnapshotRowsRequest):
                    snapshot = snapshots.get(command.request.result_id)
                    result = fetch_snapshot_rows(command.request, snapshot, connection=connection)
                elif isinstance(command, WorkerSnapshotJsonRequest):
                    snapshot = snapshots.get(command.request.result_id)
                    result = fetch_snapshot_json_rows(command.request, snapshot, connection=connection)
                elif isinstance(command, WorkerSnapshotExportRequest):
                    snapshot = snapshots.get(command.request.result_id)
                    if command.format == "csv":
                        result = fetch_snapshot_csv(
                            command.request, snapshot, connection=connection, max_bytes=start.limits.max_export_bytes
                        )
                    elif command.format == "parquet":
                        result = fetch_snapshot_parquet(
                            command.request,
                            snapshot,
                            connection=connection,
                            output_path=export_path,
                            max_bytes=start.limits.max_export_bytes,
                        )
                    else:
                        assert_never(command.format)
                elif isinstance(command, WorkerSnapshotValuesRequest):
                    snapshot = snapshots.get(command.request.result_id)
                    result = WorkerValuesResponse(
                        result=fetch_snapshot_values(command.request.column, snapshot, connection=connection)
                    )
                elif isinstance(command, WorkerSchemaRequest):
                    if len(columns) > MAX_DISPLAY_COLUMNS:
                        raise RowBlockTooLargeError("Source has too many columns")
                    result = ResultSchema(columns=columns)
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
            else:
                response = result.model_dump_json().encode("utf-8")
                response_limit = (
                    start.limits.max_response_bytes
                    if isinstance(command, WorkerSnapshotExportRequest)
                    else MAX_RESPONSE_BYTES
                )
                if len(response) > response_limit:
                    response = WorkerErrorResponse(code="response_too_large").model_dump_json().encode("utf-8")
            sys.stdout.buffer.write(response + b"\n")
            sys.stdout.buffer.flush()
    finally:
        try:
            snapshots.close()
        finally:
            connection.close()
