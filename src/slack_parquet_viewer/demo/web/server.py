"""Serve the selected local source file through the demo API."""

import os
import re
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from hashlib import sha256
from pathlib import Path

from fastapi import FastAPI, HTTPException, Query, Request, Response
from fastapi.responses import JSONResponse

from slack_parquet_viewer.demo.fixtures.paths import DEFAULT_FIXTURE_PATH
from slack_parquet_viewer.demo.web.session_manager import DemoSessionManager
from slack_parquet_viewer.demo.web.shared_views import DemoViewPublisher
from slack_parquet_viewer.demo.web.source import DemoSourceInfo, DemoSourceKind, selected_demo_source
from slack_parquet_viewer.domain.excel_export import ExcelExportError
from slack_parquet_viewer.domain.export import DEFAULT_PENDING_EXPORT_MIB, ExportFormat
from slack_parquet_viewer.domain.export_download import (
    ExportDownloadCapacityError,
    ExportDownloadTickets,
    ExportLink,
    ExportSuperseded,
    ExportTooLargeError,
    InvalidExportDownload,
)
from slack_parquet_viewer.domain.query_errors import InvalidSqlError, SqlSnapshotTooLargeError, UnknownSqlSnapshotError
from slack_parquet_viewer.domain.query_request import QueryRowRequest
from slack_parquet_viewer.domain.query_session import (
    QueryApplyResult,
    QueryRunResult,
    SnapshotExportRequest,
    SnapshotJsonPage,
    SnapshotRowRequest,
    SnapshotValuesRequest,
)
from slack_parquet_viewer.domain.row_block import RowBlock
from slack_parquet_viewer.domain.saved_view import VIEW_ID_PATTERN, SavedViewDefinition
from slack_parquet_viewer.domain.schema import ResultSchema
from slack_parquet_viewer.domain.string_filter import ValueOptionsResult
from slack_parquet_viewer.domain.viewer_launch import SlackThread, ViewerLaunchContext
from slack_parquet_viewer.domain.viewer_publication import ViewerOperationSuperseded, ViewerPublication
from slack_parquet_viewer.domain.viewer_scope import ViewerScope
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
from slack_parquet_viewer.domain.worker_limits import MIB, WorkerLimits, worker_limits_from_env
from slack_parquet_viewer.export_response import export_download_response
from slack_parquet_viewer.viewer_state.api import create_state_router
from slack_parquet_viewer.viewer_state.publishing import ViewSharing
from slack_parquet_viewer.viewer_state.store import ViewerStateStore
from slack_parquet_viewer.worker.errors import (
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
    """Build a local demo API for one fixed source file.

    Args:
        source_path: Local file selected at startup, never from a request.
        source_kind: Whether the source is generated locally or downloaded from Slack.
        limits: Worker memory, scratch, export size, and deadline settings.
        pending_export_mib: API memory reserved for prepared download links.
        state_directory: Persistent demo preferences and view definitions.

    Returns:
        A FastAPI app that serves schema and query results from the source.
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
        else "Run 'pixi run -e dev fixture-parquet' to create example data"
    )
    if source_path.suffix.casefold() == ".xlsx":
        missing_source_message = "Run 'pixi run -e dev fixture-excel' to create the example workbook"

    @asynccontextmanager
    async def lifespan(_app: FastAPI) -> AsyncIterator[None]:
        """Close the lazy row worker when the demo API stops."""
        try:
            yield
        finally:
            try:
                await session_manager.close()
            finally:
                await state_store.close()

    viewer_app = FastAPI(title="Slack Parquet Viewer example API", lifespan=lifespan)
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
    async def shared_replies() -> list[dict[str, object]]:
        """Show the synthetic reply payloads for the current demo session."""
        return list(shared_publisher.replies.values())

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

    @viewer_app.exception_handler(ViewerOperationSuperseded)
    async def superseded(_request: Request, error: ViewerOperationSuperseded) -> JSONResponse:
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
        """Return the selected source's columns in order.

        Returns:
            Column names and DuckDB types for this example dataset.

        Raises:
            HTTPException: If the source is missing or the worker cannot read its schema.
        """
        if not source_path.is_file():
            raise HTTPException(status_code=503, detail=missing_source_message)
        try:
            return (
                await session_manager.fetch_schema()
                if dataset_id is None
                else await session_manager.fetch_schema(dataset_id=dataset_id)
            )
        except WorkerOutputTooLargeError as error:
            raise HTTPException(status_code=413, detail="Schema is too large to preview") from error
        except WorkerTimeoutError as error:
            raise HTTPException(status_code=504, detail="Schema request timed out") from error
        except WorkerProcessError as error:
            raise HTTPException(status_code=503, detail="Row worker unavailable; retry") from error

    @viewer_app.post("/api/example/query/run")
    async def run_example_sql(request: QueryRowRequest) -> QueryRunResult:
        """Store one SQL SELECT over the source and return its first block."""
        if not source_path.is_file():
            raise HTTPException(status_code=503, detail=missing_source_message)
        attempt = publication.begin_query("demo", request.dataset_id)
        try:
            result = await session_manager.run_query(request)
        except InvalidSqlError as error:
            raise HTTPException(status_code=422, detail=str(error)) from error
        except SqlSnapshotTooLargeError as error:
            raise HTTPException(status_code=413, detail=str(error)) from error
        except WorkerOutputTooLargeError as error:
            raise HTTPException(status_code=413, detail="Query block is too large to preview") from error
        except WorkerTimeoutError as error:
            raise HTTPException(status_code=504, detail="SQL query timed out") from error
        except WorkerProcessError as error:
            raise HTTPException(status_code=503, detail="Row worker unavailable; retry") from error
        publication.publish_query("demo", attempt)
        downloads.activate_result("demo", result.result_id)
        return result

    @viewer_app.post("/api/example/query/apply")
    async def apply_example_view(definition: SavedViewDefinition) -> QueryApplyResult:
        """Keep the old selection active until its replacement query succeeds."""
        if definition.source.file_id != state_scope().file_id:
            raise HTTPException(status_code=422, detail="Saved view belongs to a different file")
        if not source_path.is_file():
            raise HTTPException(status_code=503, detail=missing_source_message)
        attempt = publication.begin_view("demo")
        try:
            result = await session_manager.apply_query(definition.query_request())
        except InvalidSqlError as error:
            raise HTTPException(status_code=422, detail=str(error)) from error
        except SqlSnapshotTooLargeError as error:
            raise HTTPException(status_code=413, detail=str(error)) from error
        except WorkerOutputTooLargeError as error:
            raise HTTPException(status_code=413, detail="Query block is too large to preview") from error
        except WorkerTimeoutError as error:
            raise HTTPException(status_code=504, detail="SQL query timed out") from error
        except WorkerProcessError as error:
            raise HTTPException(status_code=503, detail="Row worker unavailable; retry") from error
        publication.publish_view("demo", attempt, result.dataset.dataset_id if result.dataset else None)
        downloads.activate_result("demo", result.result_id)
        return result

    @viewer_app.post("/api/example/query/rows")
    async def get_example_query_rows(request: SnapshotRowRequest) -> RowBlock:
        """Page one stored SQL result with the current grid state."""
        if not source_path.is_file():
            raise HTTPException(status_code=503, detail=missing_source_message)
        try:
            return await session_manager.fetch_query_rows(request)
        except UnknownSqlSnapshotError as error:
            raise HTTPException(status_code=410, detail=str(error)) from error
        except InvalidSqlError as error:
            raise HTTPException(status_code=422, detail=str(error)) from error
        except WorkerOutputTooLargeError as error:
            raise HTTPException(status_code=413, detail="Query block is too large to preview") from error
        except WorkerTimeoutError as error:
            raise HTTPException(status_code=504, detail="SQL query timed out") from error
        except WorkerProcessError as error:
            raise HTTPException(status_code=503, detail="Row worker unavailable; retry") from error

    @viewer_app.post("/api/example/query/json")
    async def get_example_query_json(request: SnapshotRowRequest) -> SnapshotJsonPage:
        """Page formatted JSON from the selected demo result."""
        if not source_path.is_file():
            raise HTTPException(status_code=503, detail=missing_source_message)
        try:
            return await session_manager.fetch_query_json(request)
        except UnknownSqlSnapshotError as error:
            raise HTTPException(status_code=410, detail=str(error)) from error
        except InvalidSqlError as error:
            raise HTTPException(status_code=422, detail=str(error)) from error
        except WorkerOutputTooLargeError as error:
            raise HTTPException(status_code=413, detail="JSON page is too large to preview") from error
        except WorkerTimeoutError as error:
            raise HTTPException(status_code=504, detail="JSON page timed out") from error
        except WorkerProcessError as error:
            raise HTTPException(status_code=503, detail="Row worker unavailable; retry") from error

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
            ticket = await downloads.prepare("demo", request.result_id, format, produce)
            return ExportLink(
                download_path=http_request.url_for("download_example_export", format=format, ticket=ticket).path,
                expires_in_seconds=downloads.ttl_seconds,
            )
        except UnknownSqlSnapshotError as error:
            raise HTTPException(status_code=410, detail=str(error)) from error
        except InvalidSqlError as error:
            raise HTTPException(status_code=422, detail=str(error)) from error
        except WorkerOutputTooLargeError as error:
            raise HTTPException(
                status_code=413, detail=f"{format.upper()} export exceeds the {limits.max_export_mib} MiB limit"
            ) from error
        except WorkerTimeoutError as error:
            raise HTTPException(status_code=504, detail=f"{format.title()} export timed out") from error
        except WorkerProcessError as error:
            raise HTTPException(status_code=503, detail="Row worker unavailable; retry") from error
        except ExcelExportError as error:
            raise HTTPException(status_code=error.status_code, detail=str(error)) from error
        except ExportDownloadCapacityError as error:
            raise HTTPException(status_code=503, detail="Too many pending downloads; retry") from error
        except ExportTooLargeError as error:
            raise HTTPException(
                status_code=413, detail=f"Export exceeds the {limits.max_export_mib} MiB limit"
            ) from error
        except ExportSuperseded as error:
            raise HTTPException(status_code=409, detail="Query or export was replaced; retry") from error

    @viewer_app.get("/api/example/query/download/{format}/{ticket}", name="download_example_export")
    async def download_example_export(format: ExportFormat, ticket: str) -> Response:
        """Consume a prepared export link from the local demo."""
        try:
            _result_id, content = downloads.consume(ticket, format=format)
        except InvalidExportDownload as error:
            raise HTTPException(status_code=410, detail="Download expired or already used") from error
        return export_download_response(format, content)

    @viewer_app.post("/api/example/query/values")
    async def get_example_query_values(request: SnapshotValuesRequest) -> ValueOptionsResult:
        """Return bounded choices from one stored SQL result column."""
        if not source_path.is_file():
            raise HTTPException(status_code=503, detail=missing_source_message)
        try:
            return await session_manager.fetch_query_values(request)
        except UnknownSqlSnapshotError as error:
            raise HTTPException(status_code=410, detail=str(error)) from error
        except InvalidSqlError as error:
            raise HTTPException(status_code=422, detail=str(error)) from error
        except WorkerOutputTooLargeError as error:
            raise HTTPException(status_code=413, detail="Query choices are too large to preview") from error
        except WorkerTimeoutError as error:
            raise HTTPException(status_code=504, detail="Query choices request timed out") from error
        except WorkerProcessError as error:
            raise HTTPException(status_code=503, detail="Row worker unavailable; retry") from error

    return viewer_app


_source_path, _source_kind = selected_demo_source()
app = create_app(
    _source_path,
    source_kind=_source_kind,
    limits=worker_limits_from_env(os.environ),
    pending_export_mib=int(os.environ.get("SPV_PENDING_EXPORT_MIB", DEFAULT_PENDING_EXPORT_MIB)),
    state_directory=Path(os.environ.get("SPV_STATE_DIRECTORY", "data/demo-viewer-state")),
)
