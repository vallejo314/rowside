"""Expose Docker worker sessions only to the private API client."""

import asyncio
import hmac
import logging
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager, suppress

from fastapi import APIRouter, Depends, FastAPI, Header, HTTPException, Query, Request, Response
from fastapi.responses import JSONResponse

from slack_parquet_viewer.domain.excel_export import ExcelExportError, ExcelExportFailure
from slack_parquet_viewer.domain.export import ExportFormat
from slack_parquet_viewer.domain.query_errors import InvalidSqlError, SqlSnapshotTooLargeError, UnknownSqlSnapshotError
from slack_parquet_viewer.domain.query_request import QueryRowRequest
from slack_parquet_viewer.domain.query_session import (
    QueryApplyRequest,
    QueryApplyResult,
    QueryRunResult,
    SnapshotExportRequest,
    SnapshotExportResult,
    SnapshotJsonPage,
    SnapshotRowRequest,
    SnapshotValuesRequest,
)
from slack_parquet_viewer.domain.row_block import RowBlock
from slack_parquet_viewer.domain.schema import ResultSchema
from slack_parquet_viewer.domain.string_filter import ValueOptionsResult
from slack_parquet_viewer.domain.workbook import (
    DATASET_ID_PATTERN,
    WorkbookCatalog,
    WorkbookDataset,
    WorkbookError,
    WorkbookInspection,
    WorkbookPreview,
    WorkbookPreviewRequest,
    WorkbookSelection,
)
from slack_parquet_viewer.worker.errors import (
    InvalidSourceError,
    SupervisorCapacityError,
    UnknownSupervisorSession,
    WorkerOutputTooLargeError,
    WorkerProcessError,
    WorkerTimeoutError,
)
from slack_parquet_viewer.worker.supervisor.manager import WorkerSupervisor
from slack_parquet_viewer.worker.supervisor.models import OpenWorkerRequest, OpenWorkerResponse

_LOGGER = logging.getLogger(__name__)
_REAP_INTERVAL_SECONDS = 30


def create_supervisor_app(supervisor: WorkerSupervisor, *, api_token: str) -> FastAPI:
    """Build an internal worker API with a separate bearer credential.

    Args:
        supervisor: Host-side owner of Docker workers and private source files.
        api_token: Random API-to-supervisor secret of at least 32 characters.

    Returns:
        A FastAPI app for internal, authenticated worker requests.
    """
    if len(api_token) < 32:
        raise ValueError("Supervisor API token must contain at least 32 characters")

    @asynccontextmanager
    async def lifespan(_app: FastAPI) -> AsyncIterator[None]:
        """Reap idle workers and close them when the supervisor stops."""
        await supervisor.reap_idle()
        reaper = asyncio.create_task(_reap_idle(supervisor))
        try:
            yield
        finally:
            reaper.cancel()
            with suppress(asyncio.CancelledError):
                await reaper
            await supervisor.close_all()

    app = FastAPI(
        title="Private row worker supervisor", lifespan=lifespan, docs_url=None, redoc_url=None, openapi_url=None
    )

    def require_token(authorization: str | None = Header(default=None)) -> None:
        """Reject requests without the private API-to-supervisor token."""
        if authorization is None or not hmac.compare_digest(authorization, f"Bearer {api_token}"):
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
    for error_type in (
        UnknownSupervisorSession,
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


async def _reap_idle(supervisor: WorkerSupervisor) -> None:
    """Continue idle cleanup after one transient Docker failure."""
    while True:
        await asyncio.sleep(_REAP_INTERVAL_SECONDS)
        try:
            await supervisor.reap_idle()
        except Exception:
            _LOGGER.exception("Could not reap idle row workers")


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
    elif isinstance(error, (UnknownSupervisorSession, UnknownSqlSnapshotError)):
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
    if isinstance(error, UnknownSupervisorSession):
        content["code"] = "unknown_session"
    elif isinstance(error, UnknownSqlSnapshotError):
        content["code"] = "unknown_result"
    return JSONResponse(status_code=status, content=content)
