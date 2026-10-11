"""Serve fixed-shape row requests from one trusted Parquet source."""

import sys

from slack_parquet_viewer.data.duckdb_connection import open_restricted_parquet_connection
from slack_parquet_viewer.data.parquet_query import InvalidColumnError, RowBlockTooLargeError, fetch_parquet_rows
from slack_parquet_viewer.domain.row_request import RowRequest
from slack_parquet_viewer.worker.protocol import MAX_RESPONSE_BYTES, RowWorkerStart, WorkerErrorResponse


def main() -> None:
    """Read one source, then answer row requests until stdin closes."""
    start = RowWorkerStart.model_validate_json(sys.stdin.buffer.readline())
    source = start.source
    connection = open_restricted_parquet_connection(
        source.path, temp_directory=start.scratch_directory / "duckdb-spill"
    )
    try:
        sys.stdout.buffer.write(b"READY\n")
        sys.stdout.buffer.flush()
        for line in sys.stdin.buffer:
            request = RowRequest.model_validate_json(line)
            try:
                block = fetch_parquet_rows(
                    request,
                    source.path,
                    tie_break_column=source.tie_break_column,
                    connection=connection,
                )
            except InvalidColumnError:
                response = WorkerErrorResponse(code="invalid_column").model_dump_json().encode("utf-8")
            except RowBlockTooLargeError:
                response = WorkerErrorResponse(code="response_too_large").model_dump_json().encode("utf-8")
            else:
                response = block.model_dump_json().encode("utf-8")
                if len(response) > MAX_RESPONSE_BYTES:
                    response = WorkerErrorResponse(code="response_too_large").model_dump_json().encode("utf-8")
            sys.stdout.buffer.write(response + b"\n")
            sys.stdout.buffer.flush()
    finally:
        connection.close()


if __name__ == "__main__":
    main()
