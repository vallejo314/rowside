"""Check hosted failures retain status semantics without leaking private details."""

from typing import cast
from unittest.mock import AsyncMock, Mock

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from slack_parquet_viewer.auth.viewer_sessions import ViewerSessions
from slack_parquet_viewer.domain.query_errors import InvalidSqlError, SqlSnapshotTooLargeError, UnknownSqlSnapshotError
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
