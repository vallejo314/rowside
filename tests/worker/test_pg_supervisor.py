"""Keep the PostgreSQL supervisor bound to PostgreSQL resources."""

import asyncio
from pathlib import Path

import pytest

from rowside.domain.db_resource import DatabaseResource, DatabaseResourceRegistry
from rowside.worker.pg_protocol import PgWorkerRequest, PgWorkerResponse
from rowside.worker.pg_supervisor import DatabaseWorkerSupervisor


def test_supervisor_uses_starrocks_image_for_starrocks_resource(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    resource = DatabaseResource(
        id="warehouse",
        label="Warehouse",
        kind="starrocks",
        team_id="T123",
        host="starrocks.example.com",
        port=9030,
        database="analytics",
        username="reader",
        password_file=Path("reader.secret"),
        docker_network="rowside-starrocks",
        transport="verify_full",
    )
    images: list[str] = []

    class _Session:
        is_running = True
        active_count = 0

        def __init__(self, _resource: DatabaseResource, *, root: Path, image: str, limits: object) -> None:
            assert root == tmp_path
            images.append(image)

        async def start(self) -> None:
            pass

        async def request(self, request: PgWorkerRequest) -> PgWorkerResponse:
            return PgWorkerResponse(request_id=request.request_id, error="source_unavailable")

        async def close(self) -> None:
            pass

    monkeypatch.setattr("rowside.worker.pg_supervisor.DatabaseContainerSession", _Session)
    supervisor = DatabaseWorkerSupervisor(DatabaseResourceRegistry(resources=(resource,)), root=tmp_path)
    request = PgWorkerRequest(request_id="a" * 32, owner="viewer", viewer_key="T123:U123", operation="metadata")

    assert asyncio.run(supervisor.execute(resource.id, request)).error == "source_unavailable"
    assert images == ["rowside-starrocks-worker:local"]
