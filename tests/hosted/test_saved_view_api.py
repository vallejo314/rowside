from typing import cast
from unittest.mock import AsyncMock, Mock

from fastapi import FastAPI
from fastapi.testclient import TestClient

from slack_parquet_viewer.auth.viewer_sessions import ViewerSessions
from slack_parquet_viewer.domain.query_errors import InvalidSqlError
from slack_parquet_viewer.domain.query_session import QueryRunResult, SnapshotExportResult
from slack_parquet_viewer.domain.row_block import RowBlock
from slack_parquet_viewer.domain.schema import Column
from slack_parquet_viewer.domain.viewer_scope import ViewerScope
from slack_parquet_viewer.domain.workbook import CellRectangle, WorkbookDataset
from slack_parquet_viewer.hosted.query_api import create_hosted_query_router
from slack_parquet_viewer.hosted.query_manager import HostedQueryManager


def test_failed_workbook_apply_preserves_selection_and_export_authorization() -> None:
    sessions = ViewerSessions(b"s" * 32)
    scope = ViewerScope(team_id="T1", user_id="U1", file_id="F1")
    token = sessions.exchange(sessions.issue_launch(scope)).token
    headers = {"Authorization": f"Bearer {token}"}
    manager = Mock(spec=HostedQueryManager)
    columns = (Column(name="status", data_type="VARCHAR"),)
    old_dataset = WorkbookDataset(
        dataset_id="a" * 32,
        sheet_name="Orders",
        rectangle=CellRectangle(top=1, left=1, bottom=2, right=1),
        columns=columns,
        row_count=1,
        warnings=(),
    )
    manager.workbook_import = AsyncMock(
        side_effect=[old_dataset, old_dataset.model_copy(update={"dataset_id": "b" * 32})]
    )
    result = QueryRunResult(
        result_id="c" * 32, block=RowBlock(columns=columns, rows=(("open",),), start_row=0, end_of_result=True)
    )
    manager.run_query = AsyncMock(return_value=result)
    manager.apply_query = AsyncMock(side_effect=InvalidSqlError("Missing query column"))
    manager.fetch_query_export = AsyncMock(return_value=SnapshotExportResult.from_bytes(b"status\r\nopen\r\n"))
    app = FastAPI()
    app.include_router(create_hosted_query_router(sessions, cast(HostedQueryManager, manager)))
    with TestClient(app) as client:
        assert (
            client.post(
                "/api/viewer/workbook/select", headers=headers, json={"sheet_id": "1", "table_name": "Old"}
            ).status_code
            == 200
        )
        run_request = {"sql": "SELECT * FROM data", "dataset_id": old_dataset.dataset_id, "start_row": 0, "end_row": 50}
        assert client.post("/api/viewer/query/run", headers=headers, json=run_request).status_code == 200
        definition = {
            "source": {"file_id": "F1", "workbook": {"sheet_id": "1", "table_name": "New"}},
            "sql": "SELECT missing FROM data",
        }
        assert client.post("/api/viewer/query/apply", headers=headers, json=definition).status_code == 422
        exported = client.post("/api/viewer/query/export/csv", headers=headers, json={"result_id": result.result_id})
        assert exported.status_code == 200
        assert client.get(exported.json()["download_path"]).content == b"status\r\nopen\r\n"
        assert client.post("/api/viewer/query/run", headers=headers, json=run_request).status_code == 200
        assert client.post("/api/viewer/query/apply", json=definition).status_code == 401
        wrong_file = {**definition, "source": {"file_id": "F2"}}
        assert client.post("/api/viewer/query/apply", headers=headers, json=wrong_file).status_code == 422
