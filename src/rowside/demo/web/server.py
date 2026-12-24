"""Local demo FastAPI server (`create_app` and module-level `app`) for one startup-selected source file.

Exposes `/api/example/*` routes backed by `DemoSessionManager`,
`ViewerStateStore`, `DemoViewPublisher`, `ViewerPublication`, and
`ExportDownloadTickets`. Importing the module constructs `app` from the current
environment variables.
"""

import os
import re
from collections.abc import AsyncIterator, Iterator
from contextlib import asynccontextmanager, contextmanager
from hashlib import sha256
from pathlib import Path

from fastapi import FastAPI, HTTPException, Query, Request, Response
from fastapi.responses import JSONResponse

from rowside.demo.fixtures.paths import DEFAULT_FIXTURE_PATH
from rowside.demo.web.session_manager import DemoSessionManager
from rowside.demo.web.shared_views import DemoReply, DemoViewPublisher
from rowside.demo.web.source import DemoSourceInfo, DemoSourceKind, selected_demo_source
from rowside.domain.excel_export import ExcelExportError
from rowside.domain.export import DEFAULT_PENDING_EXPORT_MIB, ExportFormat
from rowside.domain.export_download import (
    ExportDownloadTickets,
    ExportLink,
    InvalidExportDownloadError,
)
from rowside.domain.query_errors import InvalidSqlError, SqlSnapshotTooLargeError, UnknownSqlSnapshotError
from rowside.domain.query_request import QueryRowRequest
from rowside.domain.query_session import (
    QueryApplyResult,
    QueryRunResult,
    SnapshotExportRequest,
    SnapshotJsonPage,
    SnapshotRowRequest,
    SnapshotValuesRequest,
)
from rowside.domain.row_block import RowBlock
from rowside.domain.saved_view import VIEW_ID_PATTERN, SavedSource, SavedViewDefinition
from rowside.domain.schema import ResultSchema
from rowside.domain.string_filter import ValueOptionsResult
from rowside.domain.viewer_launch import SlackThread, ViewerLaunchContext
from rowside.domain.viewer_publication import ViewerOperationSupersededError, ViewerPublication
from rowside.domain.viewer_scope import ViewerScope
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
from rowside.domain.worker_limits import MIB, WorkerLimits, worker_limits_from_env
from rowside.export_response import export_download_response, export_preparation_errors
from rowside.viewer_state.api import create_state_router
from rowside.viewer_state.publishing import ViewSharing
from rowside.viewer_state.store import ViewerStateStore
from rowside.worker.errors import (
    InvalidSourceError,
    WorkerOutputTooLargeError,
    WorkerProcessError,
    WorkerTimeoutError,
)


def create_app(
    source_path: Path = DEFAULT_FIXTURE_PATH,
    *,
    source_kind: DemoSourceKind = "generated",
    limits: WorkerLimits | None = None,
    pending_export_mib: int = DEFAULT_PENDING_EXPORT_MIB,
    state_directory: Path = Path("data/demo-viewer-state"),
) -> FastAPI:
    """Build the local demo FastAPI app pinned to `source_path`.

    `source_path` is fixed at startup rather than read from browser requests.
    Wires a lazy `DemoSessionManager`, `ViewerStateStore` under
    `state_directory`, in-memory `DemoViewPublisher` reply previews,
    `ViewerPublication` fencing (`409` on superseded runs/selections), and
    single-use `ExportDownloadTickets` bounded by `pending_export_mib` and
    `limits.max_export_bytes`. Closes the worker session and state store during
    FastAPI lifespan shutdown.
    """
    limits = limits if limits is not None else WorkerLimits()
    session_manager = DemoSessionManager(source_path, limits=limits)
    downloads = ExportDownloadTickets(
        max_export_bytes=limits.max_export_bytes, max_pending_bytes=pending_export_mib * MIB
    )
    publication = ViewerPublication()
    state_store = ViewerStateStore(state_directory)

    def state_scope() -> ViewerScope:
        """Use one synthetic identity and a stable, opaque local source reference."""
        return ViewerScope(
            team_id="demo", user_id="demo", file_id=sha256(str(source_path.resolve()).encode()).hexdigest()
        )

    source_info = DemoSourceInfo(
        kind=source_kind,
        filename="example-orders.parquet" if source_kind == "slack_file" else source_path.name,
    )
    missing_source_message = (
        "Run 'pixi run -e dev download-example-slack-file' to download the posted fixture"
        if source_kind == "slack_file"
        else "Run 'pixi run -e dev setup-demo' to create example data"
    )
    if source_path.suffix.casefold() == ".xlsx":
        missing_source_message = "Run 'pixi run -e dev setup-demo' to create the example workbook"

    @asynccontextmanager
    async def lifespan(_app: FastAPI) -> AsyncIterator[None]:
        """Close the lazy row worker and viewer state store when the demo API stops."""
        try:
            yield
        finally:
            try:
                await session_manager.close()
            finally:
                await state_store.close()

    viewer_app = FastAPI(title="Rowside Example API", lifespan=lifespan)
    shared_publisher = DemoViewPublisher()

    def demo_launch(request: Request) -> ViewerLaunchContext:
        """Allow local reply previews to reopen a selected shared record."""
        view_id = request.query_params.get("shared_view")
        if view_id is not None and re.fullmatch(VIEW_ID_PATTERN, view_id) is None:
            raise HTTPException(status_code=422, detail="Invalid shared view ID")
        return ViewerLaunchContext(thread=SlackThread(channel_id="demo", thread_ts="1.0"), shared_view_id=view_id)

    viewer_app.include_router(
        create_state_router(
            state_store,
            state_scope,
            prefix="/api/example",
            sharing=ViewSharing(state_store, shared_publisher),
            launch_context_for=demo_launch,
        )
    )

    @viewer_app.get("/api/example/shared-replies")
    async def shared_replies() -> list[DemoReply]:
        """Show the synthetic reply payloads for the current demo session."""
        return shared_publisher.list_replies()

    async def workbook_worker_error(_request: Request, error: Exception) -> JSONResponse:
        """Translate workbook-route worker failures into safe retry guidance."""
        if isinstance(error, WorkerTimeoutError):
            return JSONResponse(status_code=504, content={"detail": "Workbook request timed out; reopen the file"})
        if isinstance(error, WorkerOutputTooLargeError):
            return JSONResponse(status_code=413, content={"detail": "Workbook response exceeds the preview limit"})
        if isinstance(error, InvalidSourceError):
            return JSONResponse(status_code=415, content={"detail": "Workbook cannot be read"})
        return JSONResponse(status_code=503, content={"detail": "Workbook worker unavailable; retry"})

    for error_type in (WorkerTimeoutError, WorkerOutputTooLargeError, WorkerProcessError, InvalidSourceError):
        viewer_app.add_exception_handler(error_type, workbook_worker_error)

    @viewer_app.exception_handler(WorkbookError)
    async def workbook_error(_request: Request, error: WorkbookError) -> JSONResponse:
        """Keep known workbook guidance visible without exposing parser exceptions."""
        return JSONResponse(status_code=error.status_code, content={"detail": error.failure.model_dump(mode="json")})

    @viewer_app.exception_handler(ViewerOperationSupersededError)
    async def superseded(_request: Request, error: ViewerOperationSupersededError) -> JSONResponse:
        """Discard stale query and selection responses."""
        return JSONResponse(status_code=409, content={"detail": str(error)})

    @viewer_app.get("/api/example/workbook")
    async def workbook_catalog() -> WorkbookCatalog:
        """Discover the fixed local workbook."""
        return await session_manager.workbook_catalog()

    @viewer_app.post("/api/example/workbook/preview")
    async def workbook_preview(request: WorkbookPreviewRequest) -> WorkbookPreview:
        """Preview source coordinates without changing the active dataset."""
        return await session_manager.workbook_preview(request)

    @viewer_app.post("/api/example/workbook/select")
    async def workbook_select(request: WorkbookSelection) -> WorkbookDataset:
        """Commit a complete, validated dataset before resetting the result."""
        attempt = publication.begin_selection("demo")
        result = await session_manager.workbook_import(request)
        publication.publish_selection("demo", attempt, result.dataset_id)
        downloads.clear_result("demo")
        return result

    @viewer_app.post("/api/example/workbook/inspect")
    async def workbook_inspect(request: WorkbookSelection) -> WorkbookInspection:
        """Inspect selected column names and types before confirmation."""
        return await session_manager.workbook_inspect(request)

    @viewer_app.get("/api/example/source")
    async def get_example_source() -> DemoSourceInfo:
        """Identify the selected local source without exposing its host path."""
        return source_info

    @viewer_app.get("/api/example/schema")
    async def get_example_schema(
        dataset_id: str | None = Query(default=None, pattern=DATASET_ID_PATTERN, max_length=32),
    ) -> ResultSchema:
        """Return the selected source's ordered columns and DuckDB types."""
        if not source_path.is_file():
            raise HTTPException(status_code=503, detail=missing_source_message)
        with _worker_errors(size_detail="Schema is too large to preview", timeout_detail="Schema request timed out"):
            return (
                await session_manager.fetch_schema()
                if dataset_id is None
                else await session_manager.fetch_schema(dataset_id=dataset_id)
            )

    @viewer_app.post("/api/example/query/run")
    async def run_example_sql(request: QueryRowRequest) -> QueryRunResult:
        """Store one SQL SELECT over the source and return its first block."""
        if not source_path.is_file():
            raise HTTPException(status_code=503, detail=missing_source_message)
        attempt = publication.begin_query("demo", request.dataset_id)
        try:
            with _worker_errors(
                size_detail="Query block is too large to preview", timeout_detail="SQL query timed out"
            ):
                result = await session_manager.run_query(request)
        except InvalidSqlError as error:
            raise HTTPException(status_code=422, detail=str(error)) from error
        except SqlSnapshotTooLargeError as error:
            raise HTTPException(status_code=413, detail=str(error)) from error
        publication.publish_query("demo", attempt)
        downloads.activate_result("demo", result.result_id)
        return result

    @viewer_app.post("/api/example/query/apply")
    async def apply_example_view(definition: SavedViewDefinition) -> QueryApplyResult:
        """Keep the old selection active until its replacement query succeeds."""
        if not isinstance(definition.source, SavedSource) or definition.source.file_id != state_scope().file_id:
            raise HTTPException(status_code=422, detail="Saved view belongs to a different file")
        if not source_path.is_file():
            raise HTTPException(status_code=503, detail=missing_source_message)
        attempt = publication.begin_view("demo")
        try:
            with _worker_errors(
                size_detail="Query block is too large to preview", timeout_detail="SQL query timed out"
            ):
                result = await session_manager.apply_query(definition.query_request())
        except InvalidSqlError as error:
            raise HTTPException(status_code=422, detail=str(error)) from error
        except SqlSnapshotTooLargeError as error:
            raise HTTPException(status_code=413, detail=str(error)) from error
        publication.publish_view("demo", attempt, result.dataset.dataset_id if result.dataset else None)
        downloads.activate_result("demo", result.result_id)
        return result

    @viewer_app.post("/api/example/query/rows")
    async def get_example_query_rows(request: SnapshotRowRequest) -> RowBlock:
        """Page one stored SQL result with the current grid state."""
        if not source_path.is_file():
            raise HTTPException(status_code=503, detail=missing_source_message)
        try:
            with _worker_errors(
                size_detail="Query block is too large to preview", timeout_detail="SQL query timed out"
            ):
                return await session_manager.fetch_query_rows(request)
        except UnknownSqlSnapshotError as error:
            raise HTTPException(status_code=410, detail=str(error)) from error
        except InvalidSqlError as error:
            raise HTTPException(status_code=422, detail=str(error)) from error

    @viewer_app.post("/api/example/query/json")
    async def get_example_query_json(request: SnapshotRowRequest) -> SnapshotJsonPage:
        """Page formatted JSON from the selected demo result."""
        if not source_path.is_file():
            raise HTTPException(status_code=503, detail=missing_source_message)
        try:
            with _worker_errors(size_detail="JSON page is too large to preview", timeout_detail="JSON page timed out"):
                return await session_manager.fetch_query_json(request)
        except UnknownSqlSnapshotError as error:
            raise HTTPException(status_code=410, detail=str(error)) from error
        except InvalidSqlError as error:
            raise HTTPException(status_code=422, detail=str(error)) from error

    @viewer_app.post("/api/example/query/export/{format}")
    async def export_example_query(
        format: ExportFormat, request: SnapshotExportRequest, http_request: Request
    ) -> ExportLink:
        """Prepare a one-time link for the demo result using the current grid state."""
        if not source_path.is_file():
            raise HTTPException(status_code=503, detail=missing_source_message)

        async def produce() -> bytes:
            result = await session_manager.fetch_query_export(format, request)
            return result.content

        try:
            with (
                _worker_errors(
                    size_detail=f"{format.upper()} export exceeds the {limits.max_export_mib} MiB limit",
                    timeout_detail=f"{format.title()} export timed out",
                ),
                export_preparation_errors(
                    size_detail=f"Export exceeds the {limits.max_export_mib} MiB limit",
                ),
            ):
                ticket = await downloads.prepare("demo", request.result_id, format, produce)
                return ExportLink(
                    download_path=http_request.url_for("download_example_export", format=format, ticket=ticket).path,
                    expires_in_seconds=downloads.ttl_seconds,
                )
        except UnknownSqlSnapshotError as error:
            raise HTTPException(status_code=410, detail=str(error)) from error
        except InvalidSqlError as error:
            raise HTTPException(status_code=422, detail=str(error)) from error
        except ExcelExportError as error:
            raise HTTPException(status_code=error.status_code, detail=str(error)) from error

    @viewer_app.get("/api/example/query/download/{format}/{ticket}", name="download_example_export")
    async def download_example_export(format: ExportFormat, ticket: str) -> Response:
        """Consume a prepared export link from the local demo."""
        try:
            _result_id, content = downloads.consume(ticket, format=format)
        except InvalidExportDownloadError as error:
            raise HTTPException(status_code=410, detail="Download expired or already used") from error
        return export_download_response(format, content)

    @viewer_app.post("/api/example/query/values")
    async def get_example_query_values(request: SnapshotValuesRequest) -> ValueOptionsResult:
        """Return bounded choices from one stored SQL result column."""
        if not source_path.is_file():
            raise HTTPException(status_code=503, detail=missing_source_message)
        try:
            with _worker_errors(
                size_detail="Query choices are too large to preview", timeout_detail="Query choices request timed out"
            ):
                return await session_manager.fetch_query_values(request)
        except UnknownSqlSnapshotError as error:
            raise HTTPException(status_code=410, detail=str(error)) from error
        except InvalidSqlError as error:
            raise HTTPException(status_code=422, detail=str(error)) from error

    return viewer_app


@contextmanager
def _worker_errors(*, size_detail: str, timeout_detail: str) -> Iterator[None]:
    """Map worker size and timeout failures to route messages, and process failures to an unavailable response."""
    try:
        yield
    except WorkerOutputTooLargeError as error:
        raise HTTPException(status_code=413, detail=size_detail) from error
    except WorkerTimeoutError as error:
        raise HTTPException(status_code=504, detail=timeout_detail) from error
    except WorkerProcessError as error:
        raise HTTPException(status_code=503, detail="Row worker unavailable; retry") from error


_source = selected_demo_source()
app = create_app(
    _source.path,
    source_kind=_source.kind,
    limits=worker_limits_from_env(os.environ),
    pending_export_mib=int(os.environ.get("ROWSIDE_PENDING_EXPORT_MIB", DEFAULT_PENDING_EXPORT_MIB)),
    state_directory=Path(os.environ.get("ROWSIDE_STATE_DIRECTORY", "data/demo-viewer-state")),
)
