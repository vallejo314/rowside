"""Private loopback FastAPI app for supervised file and database workers.

Provides `create_supervisor_app`, which mounts `/internal/workers` and
(optionally) `/internal/database` behind a dedicated bearer token, runs
30-second background idle reapers, and drains all workers and late Docker
cleanups on shutdown.
"""

import asyncio
import hmac
import logging
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager

from fastapi import APIRouter, Depends, FastAPI, Header, HTTPException, Query, Request, Response
from fastapi.responses import JSONResponse

from rowside.async_cleanup import complete_cleanup
from rowside.domain.excel_export import ExcelExportError, ExcelExportFailure
from rowside.domain.export import ExportFormat
from rowside.domain.query_errors import InvalidSqlError, SqlSnapshotTooLargeError, UnknownSqlSnapshotError
from rowside.domain.query_request import QueryRowRequest
from rowside.domain.query_session import (
    QueryApplyRequest,
    QueryApplyResult,
    QueryRunResult,
    SnapshotExportRequest,
    SnapshotExportResult,
    SnapshotJsonPage,
    SnapshotRowRequest,
    SnapshotValuesRequest,
)
from rowside.domain.row_block import RowBlock
from rowside.domain.schema import ResultSchema
from rowside.domain.string_filter import ValueOptionsResult
from rowside.domain.workbook import (
    DATASET_ID_PATTERN,
    WorkbookCatalog,
    WorkbookDataset,
    WorkbookError,
    WorkbookInspection,
    WorkbookPreview,
    WorkbookPreviewRequest,
    WorkbookSelection,
)
from rowside.worker.container.lifecycle import drain_background_cleanups
from rowside.worker.db_protocol import DatabaseWorkerRequest, DatabaseWorkerResponse
from rowside.worker.db_supervisor import DatabaseWorkerSupervisor
from rowside.worker.errors import (
    InvalidSourceError,
    SupervisorCapacityError,
    UnknownSupervisorSessionError,
    WorkerOutputTooLargeError,
    WorkerProcessError,
    WorkerTimeoutError,
)
from rowside.worker.supervisor.manager import WorkerSupervisor
from rowside.worker.supervisor.models import OpenWorkerRequest, OpenWorkerResponse
from rowside.worker.supervisor.transport import require_supervisor_token

_LOGGER = logging.getLogger(__name__)
_REAP_INTERVAL_SECONDS = 30
_HEALTH_HEADERS = {"Cache-Control": "no-store"}


def create_supervisor_app(
    supervisor: WorkerSupervisor, *, api_token: str, database_supervisor: DatabaseWorkerSupervisor | None = None
) -> FastAPI:
    """Build the internal supervisor FastAPI app authenticated with `api_token`.

    Validates `api_token` via `require_supervisor_token` (`ValueError` if
    invalid) and disables Swagger/ReDoc/OpenAPI routes. Exposes unauthenticated
    `GET /healthz` returning `{"status": "ok"}` for local liveness checks. Every
    `/internal/*` route requires an exact ASCII
    `Authorization: Bearer <api_token>` match (HTTP 401 otherwise).

    Mounts `/internal/workers` for file workers: `POST ""` returns 404 when the
    staged source is missing, invalid on disk, or reopened with a different
    reader, and 503 with `Retry-After: 1` on `SupervisorCapacityError`;
    `DELETE /{session_id}` returns 204. When `database_supervisor` is provided,
    also mounts `POST /internal/database/{resource_id}/execute` (404 on
    `LookupError`) and `DELETE /internal/database/{resource_id}/executions/{request_id}`
    (204).

    Domain and worker error handlers map `WorkbookError` and `ExcelExportError`
    to their structured JSON payloads, `InvalidSourceError` to 415,
    `UnknownSupervisorSessionError` and `UnknownSqlSnapshotError` to 410 with
    their `code`, `WorkerTimeoutError` to 504, oversized outputs or snapshots
    to 413, `InvalidSqlError` to 422, and other `WorkerProcessError` failures
    to 503.

    On startup, runs one immediate `supervisor.reap_idle()` and starts
    30-second reaper tasks for file and database supervisors. On shutdown,
    cancels reapers, closes database then file supervisors, and runs
    `drain_background_cleanups` under `complete_cleanup`.

    Args:
        supervisor: Host-side owner of file Docker workers and private files.
        api_token: Random API-to-supervisor secret (at least 32 visible ASCII
            characters).
        database_supervisor: Optional owner of provisioned database workers.

    Returns:
        FastAPI app for authenticated loopback worker requests.
    """
    require_supervisor_token(api_token)

    @asynccontextmanager
    async def lifespan(_app: FastAPI) -> AsyncIterator[None]:
        """Reap idle workers and close them when the supervisor stops."""
        reapers: list[asyncio.Task[None]] = []
        try:
            await supervisor.reap_idle()
            reapers.append(asyncio.create_task(_reap_idle(supervisor, error_message="Could not reap idle row workers")))
            if database_supervisor is not None:
                reapers.append(
                    asyncio.create_task(
                        _reap_idle(database_supervisor, error_message="Could not reap idle database workers")
                    )
                )
            yield
        finally:
            await complete_cleanup(asyncio.create_task(_shutdown_workers(supervisor, database_supervisor, reapers)))

    app = FastAPI(
        title="Private row worker supervisor", lifespan=lifespan, docs_url=None, redoc_url=None, openapi_url=None
    )

    @app.get("/healthz")
    async def healthz() -> JSONResponse:
        """Report supervisor liveness without exposing configuration or secrets."""
        return JSONResponse({"status": "ok"}, headers=_HEALTH_HEADERS)

    def require_token(authorization: str | None = Header(default=None)) -> None:
        """Reject requests without the private API-to-supervisor token."""
        if (
            authorization is None
            or not authorization.isascii()
            or not hmac.compare_digest(authorization, f"Bearer {api_token}")
        ):
            raise HTTPException(status_code=401, detail="Supervisor authorization required")

    router = APIRouter(prefix="/internal/workers", dependencies=[Depends(require_token)])

    @router.post("")
    async def open_worker(request: OpenWorkerRequest) -> OpenWorkerResponse:
        """Attach one private source copy to a constrained Docker worker."""
        try:
            session_id = await supervisor.open(request.source_key, request.reader)
        except (FileNotFoundError, ValueError) as error:
            raise HTTPException(status_code=404, detail="Private source is unavailable") from error
        except SupervisorCapacityError as error:
            raise HTTPException(
                status_code=503, detail="Worker capacity reached", headers={"Retry-After": "1"}
            ) from error
        return OpenWorkerResponse(session_id=session_id)

    @router.get("/{session_id}/schema")
    async def schema(
        session_id: str, dataset_id: str | None = Query(default=None, pattern=DATASET_ID_PATTERN, max_length=32)
    ) -> ResultSchema:
        """Return schema from the assigned worker."""
        return (
            await supervisor.fetch_schema(session_id)
            if dataset_id is None
            else await supervisor.fetch_schema(session_id, dataset_id=dataset_id)
        )

    @router.get("/{session_id}/workbook")
    async def workbook_catalog(session_id: str) -> WorkbookCatalog:
        """List sheets and Tables before data exists."""
        return await supervisor.workbook_catalog(session_id)

    @router.post("/{session_id}/workbook/preview")
    async def workbook_preview(session_id: str, request: WorkbookPreviewRequest) -> WorkbookPreview:
        """Return a bounded source window."""
        return await supervisor.workbook_preview(session_id, request)

    @router.post("/{session_id}/workbook/select")
    async def workbook_import(session_id: str, request: WorkbookSelection) -> WorkbookDataset:
        """Validate and create an immutable dataset."""
        return await supervisor.workbook_import(session_id, request)

    @router.post("/{session_id}/workbook/inspect")
    async def workbook_inspect(session_id: str, request: WorkbookSelection) -> WorkbookInspection:
        """Inspect the full range before confirmation."""
        return await supervisor.workbook_inspect(session_id, request)

    @router.post("/{session_id}/query/apply")
    async def apply_query(session_id: str, request: QueryApplyRequest) -> QueryApplyResult:
        """Execute a selection and query in one worker command."""
        return await supervisor.apply_query(session_id, request)

    @router.post("/{session_id}/query/run")
    async def run_query(session_id: str, request: QueryRowRequest) -> QueryRunResult:
        """Materialize a SQL result in the assigned worker."""
        return await supervisor.run_query(session_id, request)

    @router.post("/{session_id}/query/rows")
    async def query_rows(session_id: str, request: SnapshotRowRequest) -> RowBlock:
        """Page an existing SQL result."""
        return await supervisor.fetch_query_rows(session_id, request)

    @router.post("/{session_id}/query/json")
    async def query_json(session_id: str, request: SnapshotRowRequest) -> SnapshotJsonPage:
        """Page formatted JSON from an existing SQL result."""
        return await supervisor.fetch_query_json(session_id, request)

    @router.post("/{session_id}/query/export/{format}")
    async def query_export(
        session_id: str, format: ExportFormat, request: SnapshotExportRequest
    ) -> SnapshotExportResult:
        """Export a stored SQL result in the selected format."""
        return await supervisor.fetch_query_export(session_id, format, request)

    @router.post("/{session_id}/query/values")
    async def query_values(session_id: str, request: SnapshotValuesRequest) -> ValueOptionsResult:
        """Read string choices from an existing result."""
        return await supervisor.fetch_query_values(session_id, request)

    @router.delete("/{session_id}")
    async def close_worker(session_id: str) -> Response:
        """Remove the worker and its private source file."""
        await supervisor.close(session_id)
        return Response(status_code=204)

    app.include_router(router)
    if database_supervisor is not None:
        database_router = APIRouter(prefix="/internal/database", dependencies=[Depends(require_token)])

        @database_router.post("/{resource_id}/execute")
        async def database_execute(resource_id: str, request: DatabaseWorkerRequest) -> DatabaseWorkerResponse:
            """Route a correlated command to a provisioned resource only."""
            try:
                return await database_supervisor.execute(resource_id, request)
            except LookupError as error:
                raise HTTPException(status_code=404, detail="Database resource is unavailable") from error

        @database_router.delete("/{resource_id}/executions/{request_id}")
        async def database_cancel(resource_id: str, request_id: str) -> Response:
            """Cancel one request without closing the shared resource worker."""
            await database_supervisor.cancel(resource_id, request_id)
            return Response(status_code=204)

        app.include_router(database_router)
    for error_type in (
        UnknownSupervisorSessionError,
        WorkerTimeoutError,
        WorkerOutputTooLargeError,
        WorkerProcessError,
        InvalidSourceError,
        InvalidSqlError,
        SqlSnapshotTooLargeError,
        UnknownSqlSnapshotError,
        ExcelExportError,
        WorkbookError,
    ):
        app.add_exception_handler(error_type, _worker_error_response)
    return app


async def _shutdown_workers(
    supervisor: WorkerSupervisor,
    database_supervisor: DatabaseWorkerSupervisor | None,
    reapers: list[asyncio.Task[None]],
) -> None:
    """Stop the reapers and attempt cleanup for both worker groups before reporting failures."""
    for reaper in reapers:
        reaper.cancel()
    results = await asyncio.gather(*reapers, return_exceptions=True)
    errors: list[Exception] = [result for result in results if isinstance(result, Exception)]
    if database_supervisor is not None:
        try:
            await database_supervisor.close_all()
        except Exception as error:
            errors.append(error)
    try:
        await supervisor.close_all()
    except Exception as error:
        errors.append(error)
    try:
        await drain_background_cleanups()
    except Exception as error:
        errors.append(error)
    if len(errors) == 1:
        raise errors[0]
    if errors:
        raise ExceptionGroup("Could not close worker supervisors", errors)


async def _reap_idle(supervisor: WorkerSupervisor | DatabaseWorkerSupervisor, *, error_message: str) -> None:
    """Retry idle cleanup after failures until task cancellation."""
    while True:
        await asyncio.sleep(_REAP_INTERVAL_SECONDS)
        try:
            await supervisor.reap_idle()
        except Exception:
            _LOGGER.exception(error_message)


async def _worker_error_response(_request: Request, error: Exception) -> JSONResponse:
    """Map worker failures to responses without exposing host paths."""
    if isinstance(error, WorkbookError):
        return JSONResponse(status_code=error.status_code, content=error.failure.model_dump(mode="json"))
    if isinstance(error, ExcelExportError):
        return JSONResponse(
            status_code=error.status_code,
            content=ExcelExportFailure(reason=error.reason).model_dump(mode="json"),
        )
    if isinstance(error, InvalidSourceError):
        status, detail = 415, "File cannot be previewed"
    elif isinstance(error, (UnknownSupervisorSessionError, UnknownSqlSnapshotError)):
        status, detail = 410, "Worker session or SQL result expired"
    elif isinstance(error, WorkerTimeoutError):
        status, detail = 504, "Row worker timed out"
    elif isinstance(error, (WorkerOutputTooLargeError, SqlSnapshotTooLargeError)):
        status, detail = 413, "Query result exceeds the preview limit"
    elif isinstance(error, InvalidSqlError):
        status, detail = 422, "Invalid SQL or column"
    else:
        status, detail = 503, "Row worker unavailable"
    content = {"detail": detail}
    if isinstance(error, UnknownSupervisorSessionError):
        content["code"] = "unknown_session"
    elif isinstance(error, UnknownSqlSnapshotError):
        content["code"] = "unknown_result"
    return JSONResponse(status_code=status, content=content)
