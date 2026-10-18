"""Check hosted failures retain status semantics without leaking private details."""

from typing import cast
from unittest.mock import AsyncMock, Mock

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from slack_parquet_viewer.auth.viewer_sessions import ViewerSessions
from slack_parquet_viewer.domain.excel_export import ExcelExportError, ExcelExportReason
from slack_parquet_viewer.domain.query_errors import InvalidSqlError, SqlSnapshotTooLargeError, UnknownSqlSnapshotError
from slack_parquet_viewer.domain.query_session import QueryRunResult
from slack_parquet_viewer.domain.row_block import RowBlock
from slack_parquet_viewer.domain.viewer_scope import ViewerScope
from slack_parquet_viewer.hosted.file_source import MissingSlackUserToken
from slack_parquet_viewer.hosted.query_api import create_hosted_query_router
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


@pytest.mark.parametrize(
    ("failure_type", "status"),
    [
        (MissingSlackUserToken, 401),
        (SlackUserReauthorizationRequired, 401),
        (SlackFileAccessDenied, 403),
        (UnsupportedSlackFile, 415),
        (SupervisorSourceRejected, 415),
        (WorkerOutputTooLargeError, 413),
        (SqlSnapshotTooLargeError, 413),
        (InvalidSqlError, 422),
        (UnknownSupervisorSession, 410),
        (UnknownSqlSnapshotError, 410),
        (WorkerTimeoutError, 504),
        (SlackFileLookupUnavailable, 503),
        (SlackFileDownloadError, 503),
        (HostedWorkerCapacityError, 503),
        (SupervisorCapacityError, 503),
        (WorkerProcessError, 503),
    ],
)
def test_query_failure_is_sanitized(failure_type: type[Exception], status: int) -> None:
    sessions = ViewerSessions(b"s" * 32)
    scope = ViewerScope(team_id="T1", user_id="U1", file_id="F1")
    token = sessions.exchange(sessions.issue_launch(scope)).token
    manager = Mock(spec=HostedQueryManager)
    manager.fetch_schema = AsyncMock(side_effect=failure_type("private-path-and-token"))
    app = FastAPI()
    app.include_router(create_hosted_query_router(sessions, cast(HostedQueryManager, manager)))

    with TestClient(app) as client:
        response = client.get("/api/viewer/schema", headers={"Authorization": f"Bearer {token}"})

    assert response.status_code == status
    assert "private-path-and-token" not in response.text
    assert isinstance(response.json()["detail"], str)


@pytest.mark.parametrize("reason", list(ExcelExportReason))
def test_hosted_excel_rejection_preserves_public_status_and_message(reason: ExcelExportReason) -> None:
    sessions = ViewerSessions(b"s" * 32)
    scope = ViewerScope(team_id="T1", user_id="U1", file_id="F1")
    token = sessions.exchange(sessions.issue_launch(scope)).token
    manager = Mock(spec=HostedQueryManager)
    manager.run_query = AsyncMock(
        return_value=QueryRunResult(
            result_id="a" * 32, block=RowBlock(columns=(), rows=(), start_row=0, end_of_result=True)
        )
    )
    manager.fetch_query_export = AsyncMock(side_effect=ExcelExportError(reason))
    app = FastAPI()
    app.include_router(create_hosted_query_router(sessions, cast(HostedQueryManager, manager)))
    headers = {"Authorization": f"Bearer {token}"}

    with TestClient(app) as client:
        assert (
            client.post(
                "/api/viewer/query/run", headers=headers, json={"sql": "SELECT 1", "start_row": 0, "end_row": 1}
            ).status_code
            == 200
        )
        response = client.post("/api/viewer/query/export/xlsx", headers=headers, json={"result_id": "a" * 32})

    expected = ExcelExportError(reason)
    assert response.status_code == expected.status_code
    assert response.json() == {"detail": str(expected)}
