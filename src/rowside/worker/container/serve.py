"""Answer typed requests from one assigned file source."""

import sys
from functools import partial

import duckdb
from pydantic import TypeAdapter

from rowside.data.duckdb_connection import open_restricted_source_connection
from rowside.data.excel.reader import ExcelReader, open_excel_reader
from rowside.data.file_reader import read_file_relation
from rowside.data.row_display import columns_for_relation
from rowside.data.sql_snapshot import SqlSnapshotCache
from rowside.domain.schema import Column
from rowside.domain.source_reader import XlsxReader
from rowside.domain.workbook import WorkbookError
from rowside.worker.container.commands import FileCommandContext, answer_command
from rowside.worker.container.wire import command_response
from rowside.worker.protocol import (
    WorkerErrorResponse,
    WorkerRequest,
    WorkerStart,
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
        context = FileCommandContext(
            snapshots=snapshots,
            columns=columns,
            connection=connection,
            export_path=export_path,
            limits=start.limits,
            workbook=workbook,
        )
        sys.stdout.buffer.write(b"READY\n")
        sys.stdout.buffer.flush()
        for line in sys.stdin.buffer:
            command = _REQUEST_ADAPTER.validate_json(line)
            response = command_response(partial(answer_command, command, context))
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
