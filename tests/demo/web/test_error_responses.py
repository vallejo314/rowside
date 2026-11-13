"""Preserve endpoint-specific worker failure responses in the local demo."""

from pathlib import Path
from typing import Any
from unittest.mock import AsyncMock

import pytest
from fastapi.testclient import TestClient

from rowside.demo.web.server import create_app
from rowside.demo.web.session_manager import DemoSessionManager
from rowside.domain.query_session import QueryRunResult
from rowside.domain.worker_limits import WorkerLimits
from rowside.worker.errors import WorkerOutputTooLargeError, WorkerProcessError, WorkerTimeoutError
from tests.factories.row_block import EmptyRowBlockFactory

_RESULT_ID = "a" * 32
_OPERATIONS = [
    ("fetch_schema", "schema", "Schema is too large to preview", "Schema request timed out"),
    ("run_query", "query/run", "Query block is too large to preview", "SQL query timed out"),
    ("apply_query", "query/apply", "Query block is too large to preview", "SQL query timed out"),
    ("fetch_query_rows", "query/rows", "Query block is too large to preview", "SQL query timed out"),
    ("fetch_query_json", "query/json", "JSON page is too large to preview", "JSON page timed out"),
    ("fetch_query_values", "query/values", "Query choices are too large to preview", "Query choices request timed out"),
    ("fetch_query_export", "query/export/csv", "CSV export exceeds the 2 MiB limit", "Csv export timed out"),
]


@pytest.mark.parametrize(("method", "route", "size_detail", "timeout_detail"), _OPERATIONS)
@pytest.mark.parametrize("failure", [WorkerOutputTooLargeError, WorkerTimeoutError, WorkerProcessError])
def test_worker_error_status_and_detail(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    method: str,
    route: str,
    size_detail: str,
    timeout_detail: str,
    failure: type[Exception],
) -> None:
    source = tmp_path / "orders.parquet"
    source.touch()
    monkeypatch.setattr(
        DemoSessionManager,
        "run_query",
        AsyncMock(return_value=QueryRunResult(result_id=_RESULT_ID, block=EmptyRowBlockFactory.build())),
    )
    monkeypatch.setattr(DemoSessionManager, method, AsyncMock(side_effect=failure("private worker detail")))
    app = create_app(source, limits=WorkerLimits(max_export_mib=2), state_directory=tmp_path / "state")
    with TestClient(app) as client:
        if route.startswith("query/export"):
            assert (
                client.post(
                    "/api/example/query/run", json={"sql": "SELECT 1", "start_row": 0, "end_row": 1}
                ).status_code
                == 200
            )
        if route == "schema":
            response = client.get("/api/example/schema")
        else:
            body: dict[str, Any]
            if route == "query/run":
                body = {"sql": "SELECT 1", "start_row": 0, "end_row": 1}
            elif route == "query/apply":
                file_id = client.get("/api/example/state").json()["scope"]["file_id"]
                body = {"source": {"file_id": file_id}, "sql": "SELECT 1"}
            elif route == "query/values":
                body = {"result_id": _RESULT_ID, "column": "id"}
            elif route.startswith("query/export"):
                body = {"result_id": _RESULT_ID}
            else:
                body = {"result_id": _RESULT_ID, "start_row": 0, "end_row": 1}
            response = client.post("/api/example/" + route, json=body)
    status, detail = (
        (413, size_detail)
        if failure is WorkerOutputTooLargeError
        else (504, timeout_detail)
        if failure is WorkerTimeoutError
        else (503, "Row worker unavailable; retry")
    )
    assert response.status_code == status
    assert response.json() == {"detail": detail}
