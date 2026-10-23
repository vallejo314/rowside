"""Check the private PostgreSQL client bounds and response validation."""

import asyncio
import json

import httpx2
import pytest

from rowside.domain.query_session import SnapshotExportRequest
from rowside.domain.worker_limits import WorkerLimits
from rowside.hosted.pg_client import DatabaseSupervisorClient
from rowside.worker.errors import WorkerProcessError
from rowside.worker.pg_protocol import PgWorkerRequest


def test_client_uses_export_deadline_and_rejects_invalid_responses() -> None:
    asyncio.run(_check_client())


def test_client_requires_private_token_and_loopback() -> None:
    with pytest.raises(ValueError, match="token"):
        DatabaseSupervisorClient("http://127.0.0.1:8010", api_token="weak")
    with pytest.raises(ValueError, match="loopback"):
        DatabaseSupervisorClient("http://127.0.0.1:bad", api_token="t" * 32)


async def _check_client() -> None:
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
            PgWorkerRequest(request_id="a" * 32, owner="owner", viewer_key="viewer", operation="metadata"),
        )
        await client.execute(
            "demo-analytics",
            PgWorkerRequest(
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

    async def malformed(_request: httpx2.Request) -> httpx2.Response:
        return httpx2.Response(200, content=b"bad worker response")

    client = DatabaseSupervisorClient(
        "http://127.0.0.1:8010", api_token="t" * 32, transport=httpx2.MockTransport(malformed)
    )
    try:
        with pytest.raises(WorkerProcessError, match="invalid response"):
            await client.execute(
                "demo-analytics",
                PgWorkerRequest(request_id="d" * 32, owner="owner", viewer_key="viewer", operation="metadata"),
            )
    finally:
        await client.aclose()
