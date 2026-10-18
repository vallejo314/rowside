"""Keep export links isolated across viewer launches of one Slack file."""

from typing import cast
from unittest.mock import AsyncMock

from fastapi import FastAPI
from fastapi.testclient import TestClient

from slack_parquet_viewer.auth.viewer_sessions import ViewerSessions
from slack_parquet_viewer.domain.export import ExportFormat
from slack_parquet_viewer.domain.query_request import QueryRowRequest
from slack_parquet_viewer.domain.query_session import QueryRunResult, SnapshotExportRequest, SnapshotExportResult
from slack_parquet_viewer.domain.row_block import RowBlock
from slack_parquet_viewer.domain.viewer_scope import ViewerScope
from slack_parquet_viewer.hosted.query_api import create_hosted_query_router
from slack_parquet_viewer.hosted.query_manager import HostedQueryManager


def test_cards_keep_separate_links_and_reject_a_delayed_old_export() -> None:
    sessions = ViewerSessions(b"s" * 32)
    scope = ViewerScope(team_id="T1", user_id="U1", file_id="F1")
    first_token = sessions.exchange(sessions.issue_launch(scope)).token
    second_token = sessions.exchange(sessions.issue_launch(scope)).token
    first_headers = {"Authorization": f"Bearer {first_token}"}
    second_headers = {"Authorization": f"Bearer {second_token}"}
    manager = _ExportManager()
    app = FastAPI()
    app.include_router(create_hosted_query_router(sessions, cast(HostedQueryManager, manager)))

    with TestClient(app) as client:
        first_result = _run(client, first_headers)
        first_link = _prepare(client, first_headers, first_result)
        second_result = _run(client, second_headers)
        second_link = _prepare(client, second_headers, second_result)
        latest_result = _run(client, first_headers)
        latest_link = _prepare(client, first_headers, latest_result)

        stale = client.post("/api/viewer/query/export/csv", headers=first_headers, json={"result_id": first_result})
        assert stale.status_code == 409
        assert client.get(first_link).status_code == 410
        assert client.get(latest_link).content == latest_result.encode()
        assert client.get(second_link).content == second_result.encode()
        assert manager.exported == [first_result, second_result, latest_result]


def test_xlsx_download_has_attachment_headers_and_a_single_use_ticket() -> None:
    sessions = ViewerSessions(b"s" * 32)
    scope = ViewerScope(team_id="T1", user_id="U1", file_id="F1")
    token = sessions.exchange(sessions.issue_launch(scope)).token
    headers = {"Authorization": f"Bearer {token}"}
    manager = _ExportManager()
    payload = b"PK-complete-workbook-bytes"
    export = AsyncMock(return_value=SnapshotExportResult.from_bytes(payload))
    manager.fetch_query_export = export  # type: ignore[method-assign]
    app = FastAPI()
    app.include_router(create_hosted_query_router(sessions, cast(HostedQueryManager, manager)))

    with TestClient(app) as client:
        result_id = _run(client, headers)
        request = {
            "result_id": result_id,
            "sorts": [{"column": "id", "direction": "desc"}],
            "filters": {"status": {"kind": "values", "values": ["A"]}},
        }
        prepared = client.post("/api/viewer/query/export/xlsx", headers=headers, json=request)
        assert prepared.status_code == 200
        link = prepared.json()["download_path"]
        assert "/xlsx/" in link
        assert token not in link
        assert client.get(link.replace("/xlsx/", "/csv/")).status_code == 410
        downloaded = client.get(link)
        assert downloaded.content == payload
        assert downloaded.headers["content-type"] == (
            "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet"
        )
        assert downloaded.headers["content-disposition"] == 'attachment; filename="query-result.xlsx"'
        assert downloaded.headers["cache-control"] == "no-store"
        assert downloaded.headers["x-content-type-options"] == "nosniff"
        assert client.get(link).status_code == 410
        export.assert_awaited_once_with(scope, "xlsx", SnapshotExportRequest.model_validate(request))


def _run(client: TestClient, headers: dict[str, str]) -> str:
    response = client.post(
        "/api/viewer/query/run",
        headers=headers,
        json={"sql": "SELECT 1", "start_row": 0, "end_row": 1},
    )
    assert response.status_code == 200
    return cast(str, response.json()["result_id"])


def _prepare(client: TestClient, headers: dict[str, str], result_id: str) -> str:
    response = client.post("/api/viewer/query/export/csv", headers=headers, json={"result_id": result_id})
    assert response.status_code == 200
    assert response.json()["expires_in_seconds"] == 120
    return cast(str, response.json()["download_path"])


class _ExportManager:
    def __init__(self) -> None:
        self._runs = 0
        self.exported: list[str] = []

    async def run_query(self, scope: ViewerScope, request: QueryRowRequest) -> QueryRunResult:
        self._runs += 1
        return QueryRunResult(
            result_id=f"{self._runs:032x}",
            block=RowBlock(columns=(), rows=(), start_row=0, end_of_result=True),
        )

    async def fetch_query_export(
        self, scope: ViewerScope, format: ExportFormat, request: SnapshotExportRequest
    ) -> SnapshotExportResult:
        self.exported.append(request.result_id)
        return SnapshotExportResult.from_bytes(request.result_id.encode())
