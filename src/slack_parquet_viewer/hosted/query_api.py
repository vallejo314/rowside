"""Serve viewer-scoped SQL results and one-time CSV downloads."""

import logging
from collections.abc import Awaitable
from typing import Annotated

from fastapi import APIRouter, Depends, Header, HTTPException, Request, Response

from slack_parquet_viewer.auth.api import viewer_scope_from_authorization
from slack_parquet_viewer.auth.viewer_sessions import ViewerSessions
from slack_parquet_viewer.data.sql_query import InvalidSqlError
from slack_parquet_viewer.data.sql_snapshot import SqlSnapshotTooLargeError, UnknownSqlSnapshotError
from slack_parquet_viewer.domain.csv_download import (
    CsvDownloadCapacityError,
    CsvDownloadTickets,
    CsvExportLink,
    CsvExportSuperseded,
    InvalidCsvDownload,
)
from slack_parquet_viewer.domain.query_request import QueryRowRequest
from slack_parquet_viewer.domain.query_session import (
    QueryRunResult,
    SnapshotCsvRequest,
    SnapshotJsonPage,
    SnapshotRowRequest,
    SnapshotValuesRequest,
)
from slack_parquet_viewer.domain.row_block import RowBlock
from slack_parquet_viewer.domain.schema import ResultSchema
from slack_parquet_viewer.domain.string_filter import ValueOptionsResult
from slack_parquet_viewer.domain.viewer_scope import ViewerScope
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
from slack_parquet_viewer.worker.session import WorkerOutputTooLargeError, WorkerProcessError, WorkerTimeoutError
from slack_parquet_viewer.worker.supervisor import SupervisorCapacityError, UnknownSupervisorSession
from slack_parquet_viewer.worker.supervisor_client import SupervisorSourceRejected

_LOGGER = logging.getLogger(__name__)


def create_hosted_query_router(
    sessions: ViewerSessions, manager: HostedQueryManager, *, prefix: str = "/api/viewer"
) -> APIRouter:
    """Bind each query route to the bearer session's Slack user and file."""
    router = APIRouter(prefix=prefix, tags=["viewer-data"])
    downloads = CsvDownloadTickets()

    def viewer_scope(authorization: str | None = Header(default=None)) -> ViewerScope:
        """Reject requests without a live, scoped viewer bearer token."""
        return viewer_scope_from_authorization(authorization, sessions)

    @router.get("/source")
    async def source(scope: Annotated[ViewerScope, Depends(viewer_scope)]) -> ViewerSourceInfo:
        """Identify the checked Slack file without returning its private path."""
        file = await _execute(manager.source_info(scope))
        return ViewerSourceInfo(filename=file.filename, size_bytes=file.size_bytes, reader=file.reader)

    @router.get("/schema")
    async def schema(scope: Annotated[ViewerScope, Depends(viewer_scope)]) -> ResultSchema:
        """Read the assigned file's ordered columns."""
        return await _execute(manager.fetch_schema(scope))

    @router.post("/query/run")
    async def run_query(
        request: QueryRowRequest, scope: Annotated[ViewerScope, Depends(viewer_scope)]
    ) -> QueryRunResult:
        """Run SQL once in the worker assigned to this viewer scope."""
        result = await _execute(manager.run_query(scope, request))
        downloads.invalidate_scope(scope)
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

    @router.post("/query/export/csv")
    async def export_csv(
        request: SnapshotCsvRequest, scope: Annotated[ViewerScope, Depends(viewer_scope)], http_request: Request
    ) -> CsvExportLink:
        """Prepare a one-time link for the scoped result using the current grid state."""
        attempt = downloads.begin_export(scope)
        try:
            result = await _execute(
                manager.fetch_query_csv(scope, request), large_result_detail="CSV export exceeds the 8 MiB limit"
            )
            ticket = downloads.issue(result.content, result_id=request.result_id, scope=scope, attempt=attempt)
        except CsvDownloadCapacityError as error:
            raise HTTPException(status_code=503, detail="Too many pending CSV downloads; retry") from error
        except CsvExportSuperseded as error:
            raise HTTPException(status_code=409, detail="CSV export was replaced; retry") from error
        finally:
            downloads.cancel_export(scope, attempt)
        _LOGGER.info("csv_export_ready result_id=%s", request.result_id)
        return CsvExportLink(download_path=http_request.url_for("download_csv", ticket=ticket).path)

    @router.get("/query/download/csv/{ticket}", name="download_csv")
    async def download_csv(ticket: str) -> Response:
        """Consume a prepared CSV link without requiring a viewer bearer in the URL."""
        try:
            result_id, content = downloads.consume(ticket)
        except InvalidCsvDownload as error:
            raise HTTPException(status_code=410, detail="CSV download expired or already used") from error
        _LOGGER.info("csv_download_complete result_id=%s", result_id)
        return Response(
            content=content,
            media_type="text/csv; charset=utf-8",
            headers={
                "Content-Disposition": 'attachment; filename="query-result.csv"',
                "Cache-Control": "no-store",
                "Referrer-Policy": "no-referrer",
                "X-Content-Type-Options": "nosniff",
            },
        )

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
