"""Check per-card selection publication and workbook failure boundaries."""

import asyncio
from typing import cast
from unittest.mock import AsyncMock, Mock

import httpx2
import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from slack_parquet_viewer.auth.viewer_sessions import ViewerSessions
from slack_parquet_viewer.domain.query_request import QueryRowRequest
from slack_parquet_viewer.domain.query_session import QueryRunResult, SnapshotExportResult
from slack_parquet_viewer.domain.row_block import RowBlock
from slack_parquet_viewer.domain.schema import Column
from slack_parquet_viewer.domain.viewer_scope import ViewerScope
from slack_parquet_viewer.domain.workbook import CellRectangle, WorkbookDataset, WorkbookError
from slack_parquet_viewer.hosted.query_api import create_hosted_query_router
from slack_parquet_viewer.hosted.query_manager import HostedQueryManager


def test_late_query_cannot_reactivate_old_downloads_after_dataset_switch() -> None:
    async def exercise() -> None:
        app, manager, headers = _app()
        began = asyncio.Event()
        release = asyncio.Event()

        async def run(_scope: ViewerScope, request: QueryRowRequest) -> QueryRunResult:
            if request.sql == "SELECT slow":
                began.set()
                await release.wait()
                return _result("a")
            return _result("b")

        manager.run_query = AsyncMock(side_effect=run)
        async with httpx2.AsyncClient(transport=httpx2.ASGITransport(app=app), base_url="http://test") as client:
            assert (
                await client.post(
                    "/api/viewer/workbook/select", headers=headers, json={"sheet_id": "1", "table_name": "A"}
                )
            ).status_code == 200
            pending = asyncio.create_task(
                client.post(
                    "/api/viewer/query/run",
                    headers=headers,
                    json={"sql": "SELECT slow", "dataset_id": "a" * 32, "start_row": 0, "end_row": 1},
                )
            )
            await asyncio.wait_for(began.wait(), 2)
            assert (
                await client.post(
                    "/api/viewer/workbook/select", headers=headers, json={"sheet_id": "1", "table_name": "B"}
                )
            ).status_code == 200
            assert (
                await client.post(
                    "/api/viewer/query/run",
                    headers=headers,
                    json={"sql": "SELECT new", "dataset_id": "b" * 32, "start_row": 0, "end_row": 1},
                )
            ).status_code == 200
            prepared = await client.post("/api/viewer/query/export/csv", headers=headers, json={"result_id": "b" * 32})
            assert prepared.status_code == 200
            release.set()
            assert (await pending).status_code == 409
            assert (await client.get(prepared.json()["download_path"])).status_code == 200

    asyncio.run(exercise())


def test_failed_selection_keeps_previous_dataset_and_other_cards_are_independent() -> None:
    app, manager, headers = _app()
    sessions = app.state.viewer_sessions
    scope = ViewerScope(team_id="T1", user_id="U1", file_id="F1")
    second_headers = {"Authorization": f"Bearer {sessions.exchange(sessions.issue_launch(scope)).token}"}
    with TestClient(app) as client:
        assert (
            client.post(
                "/api/viewer/workbook/select", headers=headers, json={"sheet_id": "1", "table_name": "A"}
            ).status_code
            == 200
        )
        assert (
            client.post(
                "/api/viewer/workbook/select", headers=second_headers, json={"sheet_id": "1", "table_name": "B"}
            ).status_code
            == 200
        )
        manager.workbook_import = AsyncMock(
            side_effect=WorkbookError("missing_cache", "Formula results are missing at B21")
        )
        failure = client.post(
            "/api/viewer/workbook/select", headers=headers, json={"sheet_id": "1", "table_name": "bad"}
        )
        assert failure.status_code == 422
        assert "B21" in failure.text
        for authorization, dataset_id in ((headers, "a" * 32), (second_headers, "b" * 32)):
            response = client.post(
                "/api/viewer/query/run",
                headers=authorization,
                json={"sql": "SELECT 1", "dataset_id": dataset_id, "start_row": 0, "end_row": 1},
            )
            assert response.status_code == 200
        stale = client.post(
            "/api/viewer/query/run",
            headers=headers,
            json={"sql": "SELECT 1", "dataset_id": "b" * 32, "start_row": 0, "end_row": 1},
        )
        assert stale.status_code == 410


def test_workbook_routes_require_authorization_and_validate_coordinates() -> None:
    app, manager, headers = _app()
    with TestClient(app) as client:
        assert client.get("/api/viewer/workbook").status_code == 401
        assert client.post("/api/viewer/workbook/inspect", json={"sheet_id": "1", "table_name": "A"}).status_code == 401
        assert (
            client.post("/api/viewer/workbook/preview", headers=headers, json={"sheet_id": "1", "rows": 51}).status_code
            == 422
        )
        assert (
            client.post(
                "/api/viewer/workbook/select",
                headers=headers,
                json={"sheet_id": "1", "rectangle": {"top": 1, "left": 0, "bottom": 2, "right": 3}},
            ).status_code
            == 422
        )
        assert client.get("/api/viewer/schema?dataset_id=invalid", headers=headers).status_code == 422
    manager.workbook_catalog.assert_not_awaited()
    manager.workbook_import.assert_not_awaited()
    manager.workbook_preview.assert_not_awaited()


@pytest.mark.parametrize(
    "reason, status", [("limit", 413), ("missing_cache", 422), ("invalid_workbook", 415), ("expired_dataset", 410)]
)
def test_workbook_failure_preserves_safe_guidance(reason: str, status: int) -> None:
    from slack_parquet_viewer.domain.workbook import WorkbookFailureReason

    app, manager, headers = _app()
    manager.workbook_inspect = AsyncMock(
        side_effect=WorkbookError(cast(WorkbookFailureReason, reason), "Application-generated public guidance")
    )
    with TestClient(app) as client:
        response = client.post(
            "/api/viewer/workbook/inspect", headers=headers, json={"sheet_id": "1", "table_name": "A"}
        )
    assert response.status_code == status
    assert "Application-generated public guidance" in response.text


def _app() -> tuple[FastAPI, Mock, dict[str, str]]:
    sessions = ViewerSessions(b"s" * 32)
    token = sessions.exchange(sessions.issue_launch(ViewerScope(team_id="T1", user_id="U1", file_id="F1"))).token
    manager = Mock(spec=HostedQueryManager)
    manager.workbook_import = AsyncMock(
        side_effect=lambda _scope, request: _dataset("a" if request.table_name == "A" else "b")
    )
    manager.run_query = AsyncMock(return_value=_result("a"))
    manager.fetch_query_export = AsyncMock(return_value=SnapshotExportResult.from_bytes(b"id\r\n1\r\n"))
    manager.workbook_catalog = AsyncMock()
    manager.workbook_preview = AsyncMock()
    app = FastAPI()
    app.state.viewer_sessions = sessions
    app.include_router(create_hosted_query_router(sessions, cast(HostedQueryManager, manager)))
    return app, manager, {"Authorization": f"Bearer {token}"}


def _dataset(identifier: str) -> WorkbookDataset:
    return WorkbookDataset(
        dataset_id=identifier * 32,
        sheet_name="Orders",
        rectangle=CellRectangle(top=1, left=1, bottom=2, right=1),
        columns=(Column(name="id", data_type="BIGINT"),),
        row_count=1,
        warnings=(),
    )


def _result(identifier: str) -> QueryRunResult:
    return QueryRunResult(
        result_id=identifier * 32,
        block=RowBlock(columns=(Column(name="id", data_type="BIGINT"),), rows=((1,),), start_row=0, end_of_result=True),
    )
