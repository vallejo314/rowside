"""Serve viewer-scoped SQL results and one-time export downloads."""

import logging
from collections.abc import Awaitable
from typing import Annotated

from fastapi import APIRouter, Depends, Header, HTTPException, Request, Response

from slack_parquet_viewer.auth.api import viewer_identity_from_authorization
from slack_parquet_viewer.auth.viewer_sessions import ViewerSessionIdentity, ViewerSessions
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
    QueryRunResult,
    SnapshotExportRequest,
    SnapshotJsonPage,
    SnapshotRowRequest,
    SnapshotValuesRequest,
)
from slack_parquet_viewer.domain.row_block import RowBlock
from slack_parquet_viewer.domain.schema import ResultSchema
from slack_parquet_viewer.domain.string_filter import ValueOptionsResult
from slack_parquet_viewer.domain.viewer_scope import ViewerScope
from slack_parquet_viewer.domain.worker_limits import MIB, WorkerLimits
from slack_parquet_viewer.export_response import export_download_response
from slack_parquet_viewer.hosted.file_source import MissingSlackUserToken
from slack_parquet_viewer.hosted.models import ViewerSourceInfo
from slack_parquet_viewer.hosted.query_manager import HostedQueryManager, HostedWorkerCapacityError
from slack_parquet_viewer.slack.file_access import (
    SlackFileAccessDenied,
    SlackFileLookupUnavailable,
    SlackUserReauthorizationRequired,
    UnsupportedSlackFile,
)
from slack_parquet_viewer.slack.file_download import SlackFileDownloadError
from slack_parquet_viewer.worker.errors import (
    SupervisorCapacityError,
    SupervisorSourceRejected,
    UnknownSupervisorSession,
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
    """Bind each query route to the bearer session's Slack user and file."""
    router = APIRouter(prefix=prefix, tags=["viewer-data"])
    limits = limits if limits is not None else WorkerLimits()
    downloads = ExportDownloadTickets(
        max_export_bytes=limits.max_export_bytes, max_pending_bytes=pending_export_mib * MIB
    )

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

    @router.get("/schema")
    async def schema(scope: Annotated[ViewerScope, Depends(viewer_scope)]) -> ResultSchema:
        """Read the assigned file's ordered columns."""
        return await _execute(manager.fetch_schema(scope))

    @router.post("/query/run")
    async def run_query(
        request: QueryRowRequest, identity: Annotated[ViewerSessionIdentity, Depends(viewer_identity)]
    ) -> QueryRunResult:
        """Run SQL once in the worker assigned to this viewer scope."""
        result = await _execute(manager.run_query(identity.scope, request))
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

        try:
            ticket = await downloads.prepare(owner, request.result_id, format, produce)
        except ExportDownloadCapacityError as error:
            raise HTTPException(status_code=503, detail="Too many pending downloads; retry") from error
        except ExportTooLargeError as error:
            raise HTTPException(
                status_code=413, detail=f"Export exceeds the {limits.max_export_mib} MiB limit"
            ) from error
        except ExportSuperseded as error:
            raise HTTPException(status_code=409, detail="Query or export was replaced; retry") from error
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
        except InvalidExportDownload as error:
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
    except ExcelExportError as error:
        raise HTTPException(status_code=error.status_code, detail=str(error)) from error
    except (MissingSlackUserToken, SlackUserReauthorizationRequired) as error:
        raise HTTPException(status_code=401, detail="Slack user authorization is required") from error
    except SlackFileAccessDenied as error:
        raise HTTPException(status_code=403, detail="Slack file access denied") from error
    except UnsupportedSlackFile as error:
        raise HTTPException(status_code=415, detail="Slack file cannot be previewed") from error
    except SupervisorSourceRejected as error:
        raise HTTPException(status_code=415, detail="Slack file cannot be previewed") from error
    except (WorkerOutputTooLargeError, SqlSnapshotTooLargeError) as error:
        raise HTTPException(status_code=413, detail=large_result_detail) from error
    except InvalidSqlError as error:
        raise HTTPException(status_code=422, detail="Invalid SQL or column") from error
    except (UnknownSupervisorSession, UnknownSqlSnapshotError) as error:
        raise HTTPException(status_code=410, detail="Worker session or SQL result expired") from error
    except WorkerTimeoutError as error:
        raise HTTPException(status_code=504, detail="Row worker timed out") from error
    except (SlackFileLookupUnavailable, SlackFileDownloadError) as error:
        raise HTTPException(status_code=503, detail="Could not prepare Slack file; retry") from error
    except (HostedWorkerCapacityError, SupervisorCapacityError, WorkerProcessError) as error:
        raise HTTPException(status_code=503, detail="Row worker unavailable; retry") from error
