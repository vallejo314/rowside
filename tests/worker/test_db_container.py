"""Check network isolation, CA mounts, and forwarder handshake in database containers."""

import asyncio
import json
from pathlib import Path
from typing import Any

import pytest

from rowside.worker.container.runtime import CONTAINER_CA_CERT_PATH, DOCKER_STDOUT_STREAM
from rowside.worker.db_container import DatabaseContainerSession
from rowside.worker.errors import WorkerProcessError
from tests.factories.db_resource import DatabaseResourceFactory, StarRocksResourceFactory
from tests.factories.tls import write_self_signed_cert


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


class _RecordingStream:
    def __init__(self) -> None:
        self.writes: list[bytes] = []
        self._messages = iter([type("_Msg", (), {"stream": DOCKER_STDOUT_STREAM, "data": b"READY\n"})()])

    async def __aenter__(self) -> "_RecordingStream":
        return self

    async def __aexit__(self, *_args: object) -> None:
        pass

    async def write_in(self, data: bytes) -> None:
        self.writes.append(data)

    async def read_out(self) -> object | None:
        return next(self._messages, None)

    async def close(self) -> None:
        pass


class _RecordingContainer:
    def __init__(self, stream: _RecordingStream) -> None:
        self.stream = stream
        self.started = False

    def attach(self, **_kwargs: object) -> _RecordingStream:
        return self.stream

    async def start(self) -> None:
        self.started = True

    async def delete(self, *, force: bool) -> None:
        pass


class _RecordingDocker:
    def __init__(self, network_info: dict[str, Any]) -> None:
        self.network_info = network_info
        self.created_configs: list[dict[str, Any]] = []
        self.stream = _RecordingStream()
        self.container_obj = _RecordingContainer(self.stream)
        self.networks = self
        self.containers = self

    async def get(self, _name: str) -> "_RecordingDocker":
        return self

    async def show(self) -> dict[str, Any]:
        return self.network_info

    async def create(self, config: dict[str, Any], *, name: str) -> _RecordingContainer:
        self.created_configs.append(config)
        return self.container_obj

    def container(self, _name: str) -> _RecordingContainer:
        return self.container_obj

    async def close(self) -> None:
        pass


def test_starrocks_demo_rejects_a_host_accessible_bridge(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    (tmp_path / "reader.secret").write_text("synthetic", encoding="utf-8")
    resource = StarRocksResourceFactory.build(
        id="starrocks-demo",
        label="StarRocks Demo",
        host="starrocks",
        database="rowside_demo",
        password_file=Path("reader.secret"),
        docker_network="rowside-starrocks-demo_database",
        transport="starrocks_demo",
    )
    docker = _Docker()
    monkeypatch.setattr("rowside.worker.container.lifecycle.aiodocker.Docker", lambda: docker)
    session = DatabaseContainerSession(resource, root=tmp_path)

    with pytest.raises(WorkerProcessError, match="isolated gateway"):
        asyncio.run(session.start())
    assert not docker.containers.created


def test_verify_full_container_mounts_ca_cert_and_sends_forwarder_handshake_on_internal_network(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    (tmp_path / "reader.secret").write_text("synthetic-secret", encoding="utf-8")
    ca_file, _ = write_self_signed_cert(tmp_path, "ca", "db.corp.example.com")
    resource = DatabaseResourceFactory.build(
        id="prod-pg",
        host="db.corp.example.com",
        port=25060,
        connect_host="egress-prod-pg",
        connect_port=15432,
        password_file=Path("reader.secret"),
        ca_cert_file=Path(ca_file.name),
        docker_network="rowside-egress-prod-pg",
        transport="verify_full",
    )
    docker = _RecordingDocker({"Internal": True, "EnableIPv6": False, "Options": {}})
    monkeypatch.setattr("rowside.worker.container.lifecycle.aiodocker.Docker", lambda: docker)
    session = DatabaseContainerSession(resource, root=tmp_path)

    async def exercise() -> None:
        await session.start()
        try:
            assert session.is_running
        finally:
            await session.close()

    asyncio.run(exercise())

    assert len(docker.created_configs) == 1
    host_config = docker.created_configs[0]["HostConfig"]
    assert host_config["NetworkMode"] == "rowside-egress-prod-pg"
    assert host_config["Mounts"] == [
        {
            "Type": "bind",
            "Source": str(ca_file.resolve()),
            "Target": CONTAINER_CA_CERT_PATH,
            "ReadOnly": True,
        }
    ]
    assert "synthetic-secret" not in str(docker.created_configs[0])
    handshake = json.loads(docker.stream.writes[0].decode("utf-8"))
    assert handshake["host"] == "db.corp.example.com"
    assert handshake["port"] == 25060
    assert handshake["connect_host"] == "egress-prod-pg"
    assert handshake["connect_port"] == 15432
    assert handshake["ca_cert_path"] == CONTAINER_CA_CERT_PATH
    assert handshake["transport"] == "verify_full"


@pytest.mark.parametrize(
    "network_info",
    [
        {"Internal": False, "EnableIPv6": False, "Options": {}},
        {"Internal": True, "EnableIPv6": True, "Options": {}},
    ],
    ids=["non-internal", "ipv6-enabled"],
)
def test_verify_full_still_requires_internal_ipv4_only_network(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, network_info: dict[str, Any]
) -> None:
    (tmp_path / "reader.secret").write_text("synthetic-secret", encoding="utf-8")
    resource = DatabaseResourceFactory.build(
        id="prod-pg",
        host="db.corp.example.com",
        connect_host="egress-prod-pg",
        password_file=Path("reader.secret"),
        docker_network="rowside-egress-prod-pg",
        transport="verify_full",
    )
    docker = _RecordingDocker(network_info)
    monkeypatch.setattr("rowside.worker.container.lifecycle.aiodocker.Docker", lambda: docker)
    session = DatabaseContainerSession(resource, root=tmp_path)

    with pytest.raises(WorkerProcessError, match="internal Docker network"):
        asyncio.run(session.start())
    assert not docker.created_configs


def test_container_start_rejects_missing_or_symlink_ca_cert_and_symlink_secret(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    secret_file = tmp_path / "reader.secret"
    secret_file.write_text("synthetic-secret", encoding="utf-8")
    ca_file = tmp_path / "ca.pem"
    resource = DatabaseResourceFactory.build(
        id="prod-pg",
        host="db.corp.example.com",
        password_file=Path("reader.secret"),
        ca_cert_file=Path("ca.pem"),
        docker_network="rowside-egress-prod-pg",
        transport="verify_full",
    )

    session_missing = DatabaseContainerSession(resource, root=tmp_path)
    with pytest.raises(WorkerProcessError, match="CA certificate is unavailable"):
        asyncio.run(session_missing.start())

    ca_file.write_text("not a valid pem certificate", encoding="utf-8")
    session_invalid_pem = DatabaseContainerSession(resource, root=tmp_path)
    with pytest.raises(WorkerProcessError, match="CA certificate is unavailable"):
        asyncio.run(session_invalid_pem.start())

    valid_ca, _ = write_self_signed_cert(tmp_path, "valid-ca", "db.corp.example.com")
    ca_file.write_text(valid_ca.read_text(encoding="utf-8"), encoding="utf-8")
    original_is_symlink = Path.is_symlink
    monkeypatch.setattr(Path, "is_symlink", lambda self: True if self == ca_file else original_is_symlink(self))
    session_symlink_ca = DatabaseContainerSession(resource, root=tmp_path)
    with pytest.raises(WorkerProcessError, match="CA certificate is unavailable"):
        asyncio.run(session_symlink_ca.start())

    monkeypatch.setattr(Path, "is_symlink", lambda self: True if self == secret_file else original_is_symlink(self))
    session_symlink_secret = DatabaseContainerSession(resource, root=tmp_path)
    with pytest.raises(WorkerProcessError, match="secret is unavailable"):
        asyncio.run(session_symlink_secret.start())
