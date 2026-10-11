"""Serve bounded data and metadata requests from one trusted Parquet source."""

import sys

from pydantic import BaseModel, TypeAdapter

from slack_parquet_viewer.data.duckdb_connection import open_restricted_parquet_connection
from slack_parquet_viewer.data.parquet_query import (
    InvalidColumnError,
    RowBlockTooLargeError,
    fetch_parquet_rows,
    fetch_parquet_schema,
    fetch_parquet_values,
)
from slack_parquet_viewer.worker.protocol import (
    MAX_RESPONSE_BYTES,
    RowWorkerStart,
    WorkerErrorResponse,
    WorkerRequest,
    WorkerRowsRequest,
    WorkerSchemaRequest,
    WorkerValuesResponse,
)

if sys.platform == "linux":
    from slack_parquet_viewer.worker.linux_filesystem import restrict_linux_filesystem
    from slack_parquet_viewer.worker.linux_limits import apply_linux_worker_limits
    from slack_parquet_viewer.worker.linux_network import isolate_linux_network

_REQUEST_ADAPTER: TypeAdapter[WorkerRequest] = TypeAdapter(WorkerRequest)


def main() -> None:
    """Read one source, then answer typed requests until stdin closes."""
    if sys.platform == "linux":
        apply_linux_worker_limits()
        isolate_linux_network()
    start = RowWorkerStart.model_validate_json(sys.stdin.buffer.readline())
    source = start.source
    if sys.platform == "linux":
        restrict_linux_filesystem(source.path, start.scratch_directory)
    connection = open_restricted_parquet_connection(
        source.path, temp_directory=start.scratch_directory / "duckdb-spill"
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
                elif isinstance(command, WorkerSchemaRequest):
                    result = fetch_parquet_schema(source.path, connection=connection)
                else:
                    result = WorkerValuesResponse(
                        result=fetch_parquet_values(source.path, command.column, connection=connection)
                    )
            except InvalidColumnError:
                response = WorkerErrorResponse(code="invalid_column").model_dump_json().encode("utf-8")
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


if __name__ == "__main__":
    main()
