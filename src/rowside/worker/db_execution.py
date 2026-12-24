"""Shared domain-error response mapper for database worker engines.

`database_operation_response` wraps database and snapshot operations so both
PostgreSQL and StarRocks workers emit the same `DatabaseWorkerResponse` error
codes for shared domain failures.
"""

from collections.abc import Callable

from rowside.domain.db_query import DatabaseAccessDeniedError, DatabaseQueryInterruptedError
from rowside.domain.excel_export import ExcelExportError
from rowside.domain.query_errors import (
    InvalidSqlError,
    RowBlockTooLargeError,
    SqlSnapshotTooLargeError,
    UnknownSqlSnapshotError,
)
from rowside.worker.db_protocol import DatabaseOperationResult, DatabaseWorkerResponse


def database_operation_response(
    request_id: str, operation: Callable[[], DatabaseOperationResult]
) -> DatabaseWorkerResponse:
    """Run `operation` and map shared domain errors to `DatabaseWorkerResponse`.

    Serializes successful results with `model_dump(mode="json")` and maps
    `InvalidSqlError` to `"invalid_sql"`, `SqlSnapshotTooLargeError` /
    `RowBlockTooLargeError` / `ExcelExportError` to `"result_too_large"`,
    `UnknownSqlSnapshotError` to `"expired_result"`,
    `DatabaseAccessDeniedError` to `"access_denied"`, and
    `DatabaseQueryInterruptedError` to `"timeout"`. Other errors (including
    `DatabaseSourceUnavailableError` and driver errors) propagate to the
    caller.
    """
    try:
        result = operation()
        return DatabaseWorkerResponse(request_id=request_id, result=result.model_dump(mode="json"))
    except InvalidSqlError:
        return DatabaseWorkerResponse(
            request_id=request_id, error="invalid_sql", detail="Query is invalid or disallowed"
        )
    except (SqlSnapshotTooLargeError, RowBlockTooLargeError, ExcelExportError) as error:
        return DatabaseWorkerResponse(request_id=request_id, error="result_too_large", detail=str(error))
    except UnknownSqlSnapshotError:
        return DatabaseWorkerResponse(
            request_id=request_id, error="expired_result", detail="Result expired; run the query again"
        )
    except DatabaseAccessDeniedError:
        return DatabaseWorkerResponse(
            request_id=request_id, error="access_denied", detail="Reader role cannot access this object"
        )
    except DatabaseQueryInterruptedError:
        return DatabaseWorkerResponse(request_id=request_id, error="timeout", detail="Query deadline exceeded")
