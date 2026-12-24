"""Check authentication and typed errors at the private HTTP boundary."""

import asyncio
from pathlib import Path
from unittest.mock import AsyncMock, Mock

import httpx2
import pytest
from fastapi.testclient import TestClient

from rowside.hosted.db_client import DatabaseSupervisorClient
from rowside.worker.db_protocol import DatabaseWorkerRequest, DatabaseWorkerResponse
from rowside.worker.db_supervisor import DatabaseWorkerSupervisor
from rowside.worker.errors import WorkerTimeoutError
from rowside.worker.supervisor.api import create_supervisor_app
from rowside.worker.supervisor.manager import WorkerSupervisor


def test_non_ascii_authorization_is_rejected_without_calling_workers(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    supervisor = WorkerSupervisor(tmp_path)
    opened = AsyncMock()
    monkeypatch.setattr(supervisor, "open", opened)
    app = create_supervisor_app(supervisor, api_token="s" * 32)
    with TestClient(app, raise_server_exceptions=False) as client:
        response = client.post(
            "/internal/workers",
            headers={b"Authorization": b"Bearer \xff"},
            json={"source_key": "a" * 32, "reader": {"format": "parquet"}},
        )
    assert response.status_code == 401
    opened.assert_not_called()


def test_supervisor_healthz_is_unauthenticated_while_internal_routes_require_token(tmp_path: Path) -> None:
    app = create_supervisor_app(WorkerSupervisor(tmp_path), api_token="s" * 32)
    with TestClient(app) as client:
        health = client.get("/healthz")
        unauthorized = client.post(
            "/internal/workers",
            json={"source_key": "a" * 32, "reader": {"format": "parquet"}},
        )
    assert health.status_code == 200
    assert health.json() == {"status": "ok"}
    assert health.headers["cache-control"] == "no-store"
    assert "s" * 32 not in health.text
    assert unauthorized.status_code == 401


@pytest.mark.parametrize("token", ["\xe9" * 32, "s" * 32 + "\r\n", "s" * 32 + " "])
def test_server_rejects_tokens_that_cannot_be_sent_unchanged(tmp_path: Path, token: str) -> None:
    with pytest.raises(ValueError, match="token"):
        create_supervisor_app(WorkerSupervisor(tmp_path), api_token=token)


def test_database_timeout_response_does_not_expose_internal_detail(tmp_path: Path) -> None:
    database = Mock(spec=DatabaseWorkerSupervisor)
    database.execute = AsyncMock(side_effect=WorkerTimeoutError("private-timeout-sentinel"))
    database.reap_idle = AsyncMock()
    database.close_all = AsyncMock()
    app = create_supervisor_app(WorkerSupervisor(tmp_path), api_token="s" * 32, database_supervisor=database)
    with TestClient(app) as client:
        response = client.post(
            "/internal/database/demo-analytics/execute",
            headers={"Authorization": f"Bearer {'s' * 32}"},
            json={"request_id": "a" * 32, "owner": "owner", "viewer_key": "viewer", "operation": "metadata"},
        )
    assert response.status_code == 504
    assert "private-timeout-sentinel" not in response.text


def test_client_cancellation_routes_only_to_its_execution(tmp_path: Path) -> None:
    async def exercise() -> None:
        first_entered, second_entered, release_second = asyncio.Event(), asyncio.Event(), asyncio.Event()
        first = DatabaseWorkerRequest(request_id="a" * 32, owner="first", viewer_key="first", operation="metadata")
        second = DatabaseWorkerRequest(request_id="b" * 32, owner="second", viewer_key="second", operation="metadata")

        async def execute(resource_id: str, request: DatabaseWorkerRequest) -> DatabaseWorkerResponse:
            assert resource_id == "demo-analytics"
            if request.request_id == first.request_id:
                first_entered.set()
                await asyncio.Event().wait()
            second_entered.set()
            await release_second.wait()
            return DatabaseWorkerResponse(request_id=request.request_id, result={"ok": True})

        database = Mock(spec=DatabaseWorkerSupervisor)
        database.execute = AsyncMock(side_effect=execute)
        database.cancel = AsyncMock()
        app = create_supervisor_app(WorkerSupervisor(tmp_path), api_token="s" * 32, database_supervisor=database)
        client = DatabaseSupervisorClient(
            "http://127.0.0.1:8010", api_token="s" * 32, transport=httpx2.ASGITransport(app=app)
        )
        first_task = asyncio.create_task(client.execute("demo-analytics", first))
        second_task = asyncio.create_task(client.execute("demo-analytics", second))
        try:
            await asyncio.wait_for(first_entered.wait(), 1)
            await asyncio.wait_for(second_entered.wait(), 1)
            first_task.cancel()
            with pytest.raises(asyncio.CancelledError):
                await asyncio.wait_for(first_task, 1)
            database.cancel.assert_awaited_once_with("demo-analytics", first.request_id)
            assert not second_task.done()
            release_second.set()
            assert (await asyncio.wait_for(second_task, 1)).result == {"ok": True}
        finally:
            release_second.set()
            first_task.cancel()
            second_task.cancel()
            await asyncio.gather(first_task, second_task, return_exceptions=True)
            await client.aclose()

    asyncio.run(exercise())
