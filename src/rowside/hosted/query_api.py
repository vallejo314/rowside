"""FastAPI router (`create_hosted_query_router`) for file and workbook queries and exports.

Binds source inspection, Excel workbook selection, SQL execution, Table/JSON
paging, filter value pickers, and one-time export downloads to the caller's
bearer session while keeping host file paths out of responses and errors.
"""

import logging
from collections.abc import Awaitable
from typing import Annotated

from fastapi import APIRouter, Depends, Header, HTTPException, Query, Request, Response

from rowside.auth.api import viewer_identity_from_authorization
from rowside.auth.viewer_sessions import ViewerSessionIdentity, ViewerSessions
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
from rowside.domain.saved_view import SavedSource, SavedViewDefinition
from rowside.domain.schema import ResultSchema
from rowside.domain.string_filter import ValueOptionsResult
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
from rowside.domain.worker_limits import MIB, WorkerLimits
from rowside.export_response import export_download_response, export_preparation_errors
from rowside.hosted.file_source import MissingSlackUserTokenError
from rowside.hosted.models import ViewerSourceInfo
from rowside.hosted.query_manager import HostedQueryManager, HostedWorkerCapacityError
from rowside.slack.file_access import (
    SlackFileAccessDeniedError,
    SlackFileLookupUnavailableError,
    SlackUserReauthorizationRequiredError,
    UnsupportedSlackFileError,
)
from rowside.slack.file_download import SlackFileDownloadError
from rowside.worker.errors import (
    SupervisorCapacityError,
    SupervisorSourceRejectedError,
    UnknownSupervisorSessionError,
    WorkerOutputTooLargeError,
    WorkerProcessError,
    WorkerTimeoutError,
)

_LOGGER = logging.getLogger(__name__)


def create_hosted_query_router(
    sessions: ViewerSessions,
    manager: HostedQueryManager,
    *,
    limits: WorkerLimits | None = None,
    pending_export_mib: int = DEFAULT_PENDING_EXPORT_MIB,
    prefix: str = "/api/viewer",
) -> APIRouter:
    """Build viewer-scoped routes for Slack files, workbooks, SQL, and exports.

    All routes except `/query/download/{format}/{ticket}` require a live file
    viewer bearer session (`ViewerSessionIdentity`).

    `POST /query/apply`, `POST /workbook/select`, and `POST /query/run` track
    the active dataset and query per `session_id` through `ViewerPublication`
    so a slower superseded request returns HTTP 409 instead of overwriting a
    newer result. `POST /query/apply` also rejects definitions targeting a
    different file (HTTP 422).

    `POST /query/export/{format}` prepares a one-time download ticket bounded
    by `limits.max_export_bytes` and `pending_export_mib`; redeeming the ticket
    at `GET /query/download/{format}/{ticket}` requires no bearer header and
    returns HTTP 410 if expired or already used. Worker, workbook, Excel
    export, and Slack access errors map to sanitized HTTP status codes without
    disclosing host paths.
    """
    router = APIRouter(prefix=prefix, tags=["viewer-data"])
    limits = limits if limits is not None else WorkerLimits()
    downloads = ExportDownloadTickets(
        max_export_bytes=limits.max_export_bytes, max_pending_bytes=pending_export_mib * MIB
    )
    publication = ViewerPublication()

    async def viewer_identity(authorization: str | None = Header(default=None)) -> ViewerSessionIdentity:
        """Require a live viewer session with an assigned file scope."""
        return viewer_identity_from_authorization(authorization, sessions)

    async def viewer_scope(identity: Annotated[ViewerSessionIdentity, Depends(viewer_identity)]) -> ViewerScope:
        """Return the checked file scope for query routes."""
        return identity.scope

    @router.get("/source")
    async def source(scope: Annotated[ViewerScope, Depends(viewer_scope)]) -> ViewerSourceInfo:
        """Identify the checked Slack file without returning its private path."""
        return await _execute(manager.source_info(scope))

    @router.post("/query/apply")
    async def apply_view(
        definition: SavedViewDefinition, identity: Annotated[ViewerSessionIdentity, Depends(viewer_identity)]
    ) -> QueryApplyResult:
        """Publish a restored selection and filtered query result after both succeed."""
        scope = identity.scope
        if not isinstance(definition.source, SavedSource) or definition.source.file_id != scope.file_id:
            raise HTTPException(status_code=422, detail="Saved view belongs to a different file")
        owner = identity.session_id
        attempt = publication.begin_view(owner)
        result = await _execute(manager.apply_query(scope, definition.query_request()))
        try:
            publication.publish_view(owner, attempt, result.dataset.dataset_id if result.dataset else None)
        except ViewerOperationSupersededError as error:
            raise HTTPException(status_code=409, detail=str(error)) from error
        downloads.activate_result(owner, result.result_id)
        return result

    @router.get("/schema")
    async def schema(
        scope: Annotated[ViewerScope, Depends(viewer_scope)],
        dataset_id: str | None = Query(default=None, pattern=DATASET_ID_PATTERN, max_length=32),
    ) -> ResultSchema:
        """Read the assigned file's ordered columns."""
        return await _execute(
            manager.fetch_schema(scope) if dataset_id is None else manager.fetch_schema(scope, dataset_id=dataset_id)
        )

    @router.get("/workbook")
    async def workbook_catalog(scope: Annotated[ViewerScope, Depends(viewer_scope)]) -> WorkbookCatalog:
        """Discover workbook choices after checking viewer authorization."""
        return await _execute(manager.workbook_catalog(scope))

    @router.post("/workbook/preview")
    async def workbook_preview(
        request: WorkbookPreviewRequest, scope: Annotated[ViewerScope, Depends(viewer_scope)]
    ) -> WorkbookPreview:
        """Preview source coordinates without changing the active dataset."""
        return await _execute(manager.workbook_preview(scope, request))

    @router.post("/workbook/select")
    async def workbook_select(
        request: WorkbookSelection, identity: Annotated[ViewerSessionIdentity, Depends(viewer_identity)]
    ) -> WorkbookDataset:
        """Publish a successful selection only to this viewer launch."""
        attempt = publication.begin_selection(identity.session_id)
        result = await _execute(manager.workbook_import(identity.scope, request))
        try:
            publication.publish_selection(identity.session_id, attempt, result.dataset_id)
        except ViewerOperationSupersededError as error:
            raise HTTPException(status_code=409, detail=str(error)) from error
        downloads.clear_result(identity.session_id)
        return result

    @router.post("/workbook/inspect")
    async def workbook_inspect(
        request: WorkbookSelection, scope: Annotated[ViewerScope, Depends(viewer_scope)]
    ) -> WorkbookInspection:
        """Inspect all selected values without replacing a usable dataset."""
        return await _execute(manager.workbook_inspect(scope, request))

    @router.post("/query/run")
    async def run_query(
        request: QueryRowRequest, identity: Annotated[ViewerSessionIdentity, Depends(viewer_identity)]
    ) -> QueryRunResult:
        """Run SQL once in the worker assigned to this viewer scope."""
        try:
            attempt = publication.begin_query(identity.session_id, request.dataset_id)
        except WorkbookError as error:
            raise HTTPException(status_code=error.status_code, detail=error.failure.model_dump(mode="json")) from error
        result = await _execute(manager.run_query(identity.scope, request))
        try:
            publication.publish_query(identity.session_id, attempt)
        except ViewerOperationSupersededError as error:
            raise HTTPException(status_code=409, detail=str(error)) from error
        downloads.activate_result(identity.session_id, result.result_id)
        _LOGGER.info("viewer_query_ready result_id=%s", result.result_id)
        return result

    @router.post("/query/rows")
    async def rows(request: SnapshotRowRequest, scope: Annotated[ViewerScope, Depends(viewer_scope)]) -> RowBlock:
        """Page an existing SQL result inside the assigned worker."""
        return await _execute(manager.fetch_query_rows(scope, request))

    @router.post("/query/json")
    async def json_rows(
        request: SnapshotRowRequest, scope: Annotated[ViewerScope, Depends(viewer_scope)]
    ) -> SnapshotJsonPage:
        """Page formatted JSON inside the assigned worker."""
        return await _execute(manager.fetch_query_json(scope, request))

    @router.post("/query/export/{format}")
    async def export_result(
        format: ExportFormat,
        request: SnapshotExportRequest,
        identity: Annotated[ViewerSessionIdentity, Depends(viewer_identity)],
        http_request: Request,
    ) -> ExportLink:
        """Prepare a one-time link for the scoped result using the current grid state."""
        owner = identity.session_id

        async def produce() -> bytes:
            result = await _execute(
                manager.fetch_query_export(identity.scope, format, request),
                large_result_detail=f"{format.upper()} export exceeds the {limits.max_export_mib} MiB limit",
            )
            return result.content

        with export_preparation_errors(
            size_detail=f"Export exceeds the {limits.max_export_mib} MiB limit",
        ):
            ticket = await downloads.prepare(owner, request.result_id, format, produce)
        _LOGGER.info("%s_export_ready result_id=%s", format, request.result_id)
        return ExportLink(
            download_path=http_request.url_for("download_export", format=format, ticket=ticket).path,
            expires_in_seconds=downloads.ttl_seconds,
        )

    @router.get("/query/download/{format}/{ticket}", name="download_export")
    async def download_export(format: ExportFormat, ticket: str) -> Response:
        """Consume a prepared link without requiring a viewer bearer."""
        try:
            result_id, content = downloads.consume(ticket, format=format)
        except InvalidExportDownloadError as error:
            raise HTTPException(status_code=410, detail="Download expired or already used") from error
        _LOGGER.info("%s_download_complete result_id=%s", format, result_id)
        return export_download_response(format, content)

    @router.post("/query/values")
    async def values(
        request: SnapshotValuesRequest, scope: Annotated[ViewerScope, Depends(viewer_scope)]
    ) -> ValueOptionsResult:
        """Read string choices from the assigned worker's result."""
        return await _execute(manager.fetch_query_values(scope, request))

    return router


async def _execute[Result](
    operation: Awaitable[Result], *, large_result_detail: str = "Query result exceeds the preview limit"
) -> Result:
    """Translate host-only failures without disclosing private file paths."""
    try:
        return await operation
    except WorkbookError as error:
        raise HTTPException(status_code=error.status_code, detail=error.failure.model_dump(mode="json")) from error
    except ExcelExportError as error:
        raise HTTPException(status_code=error.status_code, detail=str(error)) from error
    except (MissingSlackUserTokenError, SlackUserReauthorizationRequiredError) as error:
        raise HTTPException(status_code=401, detail="Slack user authorization is required") from error
    except SlackFileAccessDeniedError as error:
        raise HTTPException(status_code=403, detail="Slack file access denied") from error
    except (UnsupportedSlackFileError, SupervisorSourceRejectedError) as error:
        raise HTTPException(status_code=415, detail="Slack file cannot be previewed") from error
    except (WorkerOutputTooLargeError, SqlSnapshotTooLargeError) as error:
        raise HTTPException(status_code=413, detail=large_result_detail) from error
    except InvalidSqlError as error:
        raise HTTPException(status_code=422, detail="Invalid SQL or column") from error
    except (UnknownSupervisorSessionError, UnknownSqlSnapshotError) as error:
        raise HTTPException(status_code=410, detail="Worker session or SQL result expired") from error
    except WorkerTimeoutError as error:
        raise HTTPException(status_code=504, detail="Row worker timed out") from error
    except (SlackFileLookupUnavailableError, SlackFileDownloadError) as error:
        raise HTTPException(status_code=503, detail="Could not prepare Slack file; retry") from error
    except (HostedWorkerCapacityError, SupervisorCapacityError, WorkerProcessError) as error:
        raise HTTPException(status_code=503, detail="Row worker unavailable; retry") from error
