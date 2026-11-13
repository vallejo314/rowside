"""Select the database worker image for each configured engine."""

import asyncio
from pathlib import Path
from unittest.mock import AsyncMock, Mock

import pytest

from rowside.domain.db_resource import DatabaseResourceRegistry
from rowside.worker.db_protocol import DatabaseWorkerRequest, DatabaseWorkerResponse
from rowside.worker.db_supervisor import DatabaseWorkerSupervisor
from tests.factories.db_resource import StarRocksResourceFactory


def test_supervisor_uses_starrocks_image_for_starrocks_resource(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    resource = StarRocksResourceFactory.build(
        id="warehouse",
        label="Warehouse",
        password_file=Path("reader.secret"),
    )
    request = DatabaseWorkerRequest(request_id="a" * 32, owner="viewer", viewer_key="T123:U123", operation="metadata")
    session = Mock(is_running=True, active_count=0, start=AsyncMock(), close=AsyncMock())
    session.request = AsyncMock(
        return_value=DatabaseWorkerResponse(request_id=request.request_id, error="source_unavailable")
    )
    constructor = Mock(return_value=session)
    monkeypatch.setattr("rowside.worker.db_supervisor.DatabaseContainerSession", constructor)
    supervisor = DatabaseWorkerSupervisor(DatabaseResourceRegistry(resources=(resource,)), root=tmp_path)

    assert asyncio.run(supervisor.execute(resource.id, request)).error == "source_unavailable"

    constructor.assert_called_once()
    assert constructor.call_args.args == (resource,)
    assert constructor.call_args.kwargs["root"] == tmp_path
    assert constructor.call_args.kwargs["image"] == "rowside-starrocks-worker:local"
