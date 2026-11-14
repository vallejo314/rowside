"""Encode file-worker results and recoverable request failures."""

from collections.abc import Callable

from pydantic import BaseModel

from rowside.domain.excel_export import ExcelExportError
from rowside.domain.query_errors import (
    InvalidSqlError,
    RowBlockTooLargeError,
    SqlSnapshotTooLargeError,
    UnknownSqlSnapshotError,
)
from rowside.domain.workbook import WorkbookError
from rowside.worker.protocol import WorkerErrorResponse


def command_response(operation: Callable[[], bytes]) -> bytes:
    """Return encoded results or the file protocol's recoverable error response."""
    try:
        return operation()
    except WorkbookError as error:
        failure = WorkerErrorResponse(code="invalid_workbook", workbook_failure=error.failure)
    except ExcelExportError as error:
        failure = WorkerErrorResponse(code="invalid_export", detail=error.reason.value)
    except InvalidSqlError as error:
        failure = WorkerErrorResponse(code="invalid_sql", detail=str(error))
    except SqlSnapshotTooLargeError as error:
        failure = WorkerErrorResponse(code="result_too_large", detail=str(error))
    except UnknownSqlSnapshotError as error:
        failure = WorkerErrorResponse(code="unknown_result", detail=str(error))
    except RowBlockTooLargeError:
        failure = WorkerErrorResponse(code="response_too_large")
    return failure.model_dump_json().encode("utf-8")


def encode_response(result: BaseModel, max_bytes: int) -> bytes:
    """Encode a response and reject it if the wire output exceeds its byte limit."""
    response = result.model_dump_json().encode("utf-8")
    if len(response) > max_bytes:
        raise RowBlockTooLargeError("Worker response exceeds the output limit")
    return response
