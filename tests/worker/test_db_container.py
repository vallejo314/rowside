"""Require an isolated gateway before starting a plaintext database worker."""

import asyncio
from pathlib import Path

import pytest

from rowside.domain.db_resource import DatabaseResource
from rowside.worker.errors import WorkerProcessError
from rowside.worker.pg_container import DatabaseContainerSession


class _Network:
    async def show(self) -> dict[str, object]:
        return {
            "Internal": True,
            "EnableIPv6": False,
            "Options": {"com.docker.network.bridge.gateway_mode_ipv4": "nat"},
        }


class _Networks:
    async def get(self, _name: str) -> _Network:
        return _Network()


class _Container:
    async def delete(self, *, force: bool) -> None:
        pass


class _Containers:
    def __init__(self) -> None:
        self.created = False

    async def create(self, *_args: object, **_kwargs: object) -> None:
        self.created = True
        raise AssertionError("Network validation must run before container creation")

    def container(self, _name: str) -> _Container:
        return _Container()


class _Docker:
    def __init__(self) -> None:
        self.networks = _Networks()
        self.containers = _Containers()

    async def close(self) -> None:
        pass


def test_starrocks_demo_rejects_a_host_accessible_bridge(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    (tmp_path / "reader.secret").write_text("synthetic", encoding="utf-8")
    resource = DatabaseResource(
        id="starrocks-demo",
        label="StarRocks Demo",
        kind="starrocks",
        team_id="T123",
        host="starrocks",
        port=9030,
        database="rowside_demo",
        username="reader",
        password_file=Path("reader.secret"),
        docker_network="rowside-starrocks-demo_database",
        transport="starrocks_demo",
    )
    docker = _Docker()
    monkeypatch.setattr("rowside.worker.pg_container.aiodocker.Docker", lambda: docker)
    session = DatabaseContainerSession(resource, root=tmp_path)

    with pytest.raises(WorkerProcessError, match="isolated gateway"):
        asyncio.run(session.start())
    assert not docker.containers.created
