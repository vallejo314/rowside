"""Answer typed requests from one assigned Parquet source."""

import sys

from pydantic import BaseModel, TypeAdapter

from slack_parquet_viewer.data.duckdb_connection import (
    WORKER_MEMORY_LIMIT,
    WORKER_TEMP_LIMIT,
    open_restricted_parquet_connection,
)
from slack_parquet_viewer.data.parquet_query import (
    InvalidColumnError,
    fetch_parquet_rows,
    fetch_parquet_schema,
    fetch_parquet_values,
)
from slack_parquet_viewer.data.row_display import RowBlockTooLargeError
from slack_parquet_viewer.data.sql_query import InvalidSqlError, fetch_sql_rows, fetch_sql_values
from slack_parquet_viewer.worker.protocol import (
    MAX_RESPONSE_BYTES,
    RowWorkerStart,
    WorkerErrorResponse,
    WorkerQueryRowsRequest,
    WorkerQueryValuesRequest,
    WorkerRequest,
    WorkerRowsRequest,
    WorkerSchemaRequest,
    WorkerValuesResponse,
)

_REQUEST_ADAPTER: TypeAdapter[WorkerRequest] = TypeAdapter(WorkerRequest)


def serve(
    start: RowWorkerStart,
    *,
    memory_limit: str = WORKER_MEMORY_LIMIT,
    temp_limit: str = WORKER_TEMP_LIMIT,
) -> None:
    """Answer requests after the caller has applied its isolation policy.

    Args:
        start: Assigned source and private scratch directory.
        memory_limit: DuckDB's allocation ceiling for this worker.
        temp_limit: DuckDB's spill quota within private scratch.
    """
    source = start.source
    connection = open_restricted_parquet_connection(
        source.path,
        temp_directory=start.scratch_directory / "duckdb-spill",
        memory_limit=memory_limit,
        temp_limit=temp_limit,
    )
    try:
        sys.stdout.buffer.write(b"READY\n")
        sys.stdout.buffer.flush()
        for line in sys.stdin.buffer:
            command = _REQUEST_ADAPTER.validate_json(line)
            try:
                result: BaseModel
                if isinstance(command, WorkerRowsRequest):
                    result = fetch_parquet_rows(
                        command.request,
                        source.path,
                        tie_break_column=source.tie_break_column,
                        connection=connection,
                    )
                elif isinstance(command, WorkerQueryRowsRequest):
                    result = fetch_sql_rows(command.request, source.path, connection=connection)
                elif isinstance(command, WorkerQueryValuesRequest):
                    result = WorkerValuesResponse(
                        result=fetch_sql_values(command.request, source.path, connection=connection)
                    )
                elif isinstance(command, WorkerSchemaRequest):
                    result = fetch_parquet_schema(source.path, connection=connection)
                else:
                    result = WorkerValuesResponse(
                        result=fetch_parquet_values(source.path, command.column, connection=connection)
                    )
            except InvalidColumnError:
                response = WorkerErrorResponse(code="invalid_column").model_dump_json().encode("utf-8")
            except InvalidSqlError as error:
                response = WorkerErrorResponse(code="invalid_sql", detail=str(error)).model_dump_json().encode("utf-8")
            except RowBlockTooLargeError:
                response = WorkerErrorResponse(code="response_too_large").model_dump_json().encode("utf-8")
            else:
                response = result.model_dump_json().encode("utf-8")
                if len(response) > MAX_RESPONSE_BYTES:
                    response = WorkerErrorResponse(code="response_too_large").model_dump_json().encode("utf-8")
            sys.stdout.buffer.write(response + b"\n")
            sys.stdout.buffer.flush()
    finally:
        connection.close()
