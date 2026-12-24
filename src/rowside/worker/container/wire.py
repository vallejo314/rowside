"""Wire response encoding and recoverable error framing for file workers.

Defines `encode_response` and `command_response`. Maps domain query, workbook,
and export errors into `WorkerErrorResponse` JSON bytes so the worker stays
alive across user errors while letting unexpected failures terminate the
process.
"""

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
    """Run `operation` and serialize recoverable domain errors as `WorkerErrorResponse` JSON.

    Catches `WorkbookError`, `ExcelExportError`, `InvalidSqlError`,
    `SqlSnapshotTooLargeError`, `UnknownSqlSnapshotError`, and
    `RowBlockTooLargeError`, returning a UTF-8 JSON `WorkerErrorResponse`. Any
    other exception propagates so fatal worker bugs crash the child process.
    """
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
    """Serialize `result` to UTF-8 JSON and raise `RowBlockTooLargeError` if over `max_bytes`."""
    response = result.model_dump_json().encode("utf-8")
    if len(response) > max_bytes:
        raise RowBlockTooLargeError("Worker response exceeds the output limit")
    return response
