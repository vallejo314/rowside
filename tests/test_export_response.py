"""Check export preparation errors at the demo, file, and database routes."""

from pathlib import Path
from typing import cast
from unittest.mock import AsyncMock, Mock

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from rowside.auth.viewer_sessions import ViewerSessions
from rowside.demo.web.server import create_app
from rowside.domain.db_resource import DatabaseResourceRegistry
from rowside.domain.export_download import (
    ExportDownloadCapacityError,
    ExportDownloadTickets,
    ExportSupersededError,
    ExportTooLargeError,
)
from rowside.domain.viewer_scope import DatabaseViewerScope, ViewerScope
from rowside.domain.worker_limits import WorkerLimits
from rowside.hosted.db_query_api import DatabaseWorkerClient, create_database_query_router
from rowside.hosted.query_api import create_hosted_query_router
from rowside.hosted.query_manager import HostedQueryManager
from tests.factories.db_resource import DatabaseResourceFactory


@pytest.mark.parametrize("kind", ["demo", "file", "database"])
@pytest.mark.parametrize(
    ("failure", "status"),
    [(ExportDownloadCapacityError, 503), (ExportTooLargeError, 413), (ExportSupersededError, 409)],
)
def test_export_preparation_retains_status_and_message(
    kind: str, failure: type[Exception], status: int, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(ExportDownloadTickets, "prepare", AsyncMock(side_effect=failure("private ticket detail")))
    limits = WorkerLimits(max_export_mib=2)
    payload = {"result_id": "a" * 32}
    headers: dict[str, str] = {}
    if kind == "demo":
        source = tmp_path / "orders.parquet"
        source.touch()
        app = create_app(source, limits=limits, state_directory=tmp_path / "state")
        route = "/api/example/query/export/csv"
    else:
        sessions = ViewerSessions(b"s" * 32)
        app = FastAPI()
        if kind == "file":
            scope = ViewerScope(team_id="T1", user_id="U1", file_id="F1")
            token = sessions.exchange(sessions.issue_launch(scope)).token
            app.include_router(create_hosted_query_router(sessions, cast(HostedQueryManager, Mock()), limits=limits))
            route = "/api/viewer/query/export/csv"
        else:
            resource = DatabaseResourceFactory.build(id="warehouse", allowed_user_ids=frozenset({"U1"}))
            scope_db = DatabaseViewerScope(team_id=resource.team_id, user_id="U1")
            token = sessions.exchange(sessions.issue_launch(scope_db)).token
            app.include_router(
                create_database_query_router(
                    sessions,
                    DatabaseResourceRegistry(resources=(resource,)),
                    cast(DatabaseWorkerClient, Mock()),
                    limits=limits,
                )
            )
            payload["resource_id"] = resource.id
            route = "/database/query/export/csv"
        headers = {"Authorization": f"Bearer {token}"}
    with TestClient(app) as client:
        response = client.post(route, headers=headers, json=payload)
    details = (
        {503: "Too many pending downloads", 413: "Export exceeds the size limit", 409: "Result or export was replaced"}
        if kind == "database"
        else {
            503: "Too many pending downloads; retry",
            413: "Export exceeds the 2 MiB limit",
            409: "Query or export was replaced; retry",
        }
    )
    assert response.status_code == status
    assert response.json() == {"detail": details[status]}
