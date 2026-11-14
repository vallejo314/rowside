"""Check private database client budgets, cancellation and response validation."""

import asyncio
import json
import traceback

import httpx2
import pytest

from rowside.domain.query_session import SnapshotExportRequest
from rowside.domain.worker_limits import WorkerLimits
from rowside.hosted.db_client import DatabaseSupervisorClient
from rowside.worker.db_protocol import DatabaseWorkerRequest
from rowside.worker.errors import WorkerProcessError, WorkerTimeoutError


def test_client_uses_operation_and_export_deadlines() -> None:
    async def exercise() -> None:
        observed: dict[str, float] = {}

        async def reply(request: httpx2.Request) -> httpx2.Response:
            payload = json.loads(request.content)
            observed[payload["operation"]] = request.extensions["timeout"]["read"]
            return httpx2.Response(200, json={"request_id": payload["request_id"], "result": {}})

        client = DatabaseSupervisorClient(
            "http://127.0.0.1:8010",
            api_token="t" * 32,
            limits=WorkerLimits(export_timeout_seconds=180),
            transport=httpx2.MockTransport(reply),
        )
        try:
            await client.execute(
                "demo-analytics",
                DatabaseWorkerRequest(request_id="a" * 32, owner="owner", viewer_key="viewer", operation="metadata"),
            )
            await client.execute(
                "demo-analytics",
                DatabaseWorkerRequest(
                    request_id="b" * 32,
                    owner="owner",
                    viewer_key="viewer",
                    operation="export",
                    export=SnapshotExportRequest(result_id="c" * 32),
                    format="csv",
                ),
            )
        finally:
            await client.aclose()
        assert observed == {"metadata": 45, "export": 210}

    asyncio.run(exercise())


def test_client_rejects_malformed_json_response() -> None:
    async def exercise() -> None:
        async def malformed(_request: httpx2.Request) -> httpx2.Response:
            return httpx2.Response(200, content=b"bad worker response")

        client = DatabaseSupervisorClient(
            "http://127.0.0.1:8010", api_token="t" * 32, transport=httpx2.MockTransport(malformed)
        )
        try:
            with pytest.raises(WorkerProcessError, match="invalid response"):
                await client.execute(
                    "demo-analytics",
                    DatabaseWorkerRequest(
                        request_id="d" * 32, owner="owner", viewer_key="viewer", operation="metadata"
                    ),
                )
        finally:
            await client.aclose()

    asyncio.run(exercise())


def test_client_requires_private_token_and_loopback() -> None:
    with pytest.raises(ValueError, match="token"):
        DatabaseSupervisorClient("http://127.0.0.1:8010", api_token="weak")
    with pytest.raises(ValueError, match="loopback"):
        DatabaseSupervisorClient("http://127.0.0.1:bad", api_token="t" * 32)


@pytest.mark.parametrize("status", [301, 307, 504])
def test_client_preserves_timeout_and_rejects_redirects(status: int) -> None:
    async def exercise() -> None:
        client = DatabaseSupervisorClient(
            "http://127.0.0.1:8010",
            api_token="t" * 32,
            transport=httpx2.MockTransport(
                lambda _request: httpx2.Response(status, json={"request_id": "a" * 32, "result": {}})
            ),
        )
        try:
            with pytest.raises(WorkerTimeoutError if status == 504 else WorkerProcessError):
                await client.execute("demo-analytics", _metadata_request())
        finally:
            await client.aclose()

    asyncio.run(exercise())


def test_invalid_database_response_does_not_escape_in_traceback() -> None:
    async def exercise() -> None:
        client = DatabaseSupervisorClient(
            "http://127.0.0.1:8010",
            api_token="t" * 32,
            transport=httpx2.MockTransport(
                lambda _request: httpx2.Response(200, json={"request_id": {"private": "response-sentinel"}})
            ),
        )
        try:
            with pytest.raises(WorkerProcessError) as raised:
                await client.execute("demo-analytics", _metadata_request())
            assert "response-sentinel" not in "".join(traceback.format_exception(raised.value))
        finally:
            await client.aclose()

    asyncio.run(exercise())


@pytest.mark.parametrize("timeout", [False, True], ids=["caller-cancel", "transport-timeout"])
def test_interrupted_request_sends_targeted_cancel(timeout: bool) -> None:
    async def exercise() -> None:
        entered = asyncio.Event()
        seen: list[tuple[str, str]] = []

        async def respond(request: httpx2.Request) -> httpx2.Response:
            seen.append((request.method, request.url.path))
            if request.method == "DELETE":
                return httpx2.Response(204)
            entered.set()
            if timeout:
                raise httpx2.ReadTimeout("synthetic timeout")
            await asyncio.Event().wait()
            raise AssertionError("Request should have been cancelled")

        client = DatabaseSupervisorClient(
            "http://127.0.0.1:8010", api_token="t" * 32, transport=httpx2.MockTransport(respond)
        )
        task = asyncio.create_task(client.execute("demo-analytics", _metadata_request()))
        try:
            await asyncio.wait_for(entered.wait(), 1)
            if not timeout:
                task.cancel()
            with pytest.raises(WorkerTimeoutError if timeout else asyncio.CancelledError):
                await task
            assert seen == [
                ("POST", "/internal/database/demo-analytics/execute"),
                ("DELETE", f"/internal/database/demo-analytics/executions/{'a' * 32}"),
            ]
        finally:
            task.cancel()
            await asyncio.gather(task, return_exceptions=True)
            await client.aclose()

    asyncio.run(exercise())


@pytest.mark.parametrize("failure", ["status", "connection", "stall"])
def test_cancel_delivery_failure_preserves_request_timeout(failure: str, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr("rowside.hosted.db_client._CANCEL_TIMEOUT_SECONDS", 0.02)

    async def exercise() -> None:
        cancelled: list[str] = []

        async def respond(request: httpx2.Request) -> httpx2.Response:
            if request.method == "POST":
                raise httpx2.ReadTimeout("request-timeout-sentinel")
            cancelled.append(request.url.path)
            if failure == "connection":
                raise httpx2.ConnectError("cancel-connection-sentinel")
            if failure == "stall":
                await asyncio.Event().wait()
            return httpx2.Response(503)

        client = DatabaseSupervisorClient(
            "http://127.0.0.1:8010", api_token="t" * 32, transport=httpx2.MockTransport(respond)
        )
        try:
            with pytest.raises(WorkerTimeoutError) as raised:
                await asyncio.wait_for(client.execute("demo-analytics", _metadata_request()), 1)
            assert "request-timeout-sentinel" in "".join(traceback.format_exception(raised.value))
            assert len(cancelled) == 1
        finally:
            await client.aclose()

    asyncio.run(exercise())


def test_repeated_cancellation_waits_for_targeted_cancel() -> None:
    async def exercise() -> None:
        executing, cancelling, release = asyncio.Event(), asyncio.Event(), asyncio.Event()
        sent: list[str] = []

        async def respond(request: httpx2.Request) -> httpx2.Response:
            sent.append(request.method)
            if request.method == "POST":
                executing.set()
                await asyncio.Event().wait()
            cancelling.set()
            await release.wait()
            return httpx2.Response(204)

        client = DatabaseSupervisorClient(
            "http://127.0.0.1:8010", api_token="t" * 32, transport=httpx2.MockTransport(respond)
        )
        task = asyncio.create_task(client.execute("demo-analytics", _metadata_request()))
        try:
            await asyncio.wait_for(executing.wait(), 1)
            task.cancel()
            await asyncio.wait_for(cancelling.wait(), 1)
            task.cancel()
            await asyncio.sleep(0)
            assert not task.done()
            release.set()
            with pytest.raises(asyncio.CancelledError):
                await asyncio.wait_for(task, 1)
            assert sent == ["POST", "DELETE"]
        finally:
            release.set()
            task.cancel()
            await asyncio.gather(task, return_exceptions=True)
            await client.aclose()

    asyncio.run(exercise())


def test_client_rejects_a_response_for_another_request() -> None:
    async def exercise() -> None:
        client = DatabaseSupervisorClient(
            "http://127.0.0.1:8010",
            api_token="t" * 32,
            transport=httpx2.MockTransport(
                lambda _request: httpx2.Response(200, json={"request_id": "b" * 32, "result": {}})
            ),
        )
        try:
            with pytest.raises(WorkerProcessError, match="mismatched"):
                await client.execute("demo-analytics", _metadata_request())
        finally:
            await client.aclose()

    asyncio.run(exercise())


def _metadata_request() -> DatabaseWorkerRequest:
    return DatabaseWorkerRequest(request_id="a" * 32, owner="owner", viewer_key="viewer", operation="metadata")
