"""Keep the database worker's Docker policy distinct from the offline file worker."""

from pathlib import Path

import pytest

from rowside.worker.container.runtime import (
    CONTAINER_CA_CERT_PATH,
    docker_database_worker_config,
    docker_pg_worker_config,
    docker_worker_config,
)
from tests.factories.db_resource import DatabaseResourceFactory, StarRocksResourceFactory


def test_database_worker_has_only_provisioned_network_and_no_secret_in_docker_config(tmp_path: Path) -> None:
    resource = DatabaseResourceFactory.build(
        id="demo-analytics",
        allowed_user_ids=frozenset({"U123"}),
        username="rowside_reader",
        password_file=Path("reader.secret"),
        docker_network="rowside-pg-demo_database",
    )
    config = docker_pg_worker_config(resource)
    host = config["HostConfig"]
    assert host["NetworkMode"] == "rowside-pg-demo_database"
    assert host["ReadonlyRootfs"] is True
    assert host["CapDrop"] == ["ALL"]
    assert host["PidsLimit"] > 0
    assert "Mounts" not in host and "PortBindings" not in host
    assert "reader.secret" not in str(config) and "rowside_reader" not in str(config)
    source = tmp_path / "source"
    source.write_bytes(b"data")
    assert docker_worker_config(source, image="rowside-worker:local")["HostConfig"]["NetworkMode"] == "none"


def test_postgres_container_rejects_starrocks_resource() -> None:
    resource = StarRocksResourceFactory.build(
        id="warehouse",
        password_file=Path("reader.secret"),
    )
    with pytest.raises(ValueError, match="PostgreSQL resource"):
        docker_pg_worker_config(resource)


def test_database_worker_mounts_custom_ca_cert_read_only_and_rejects_invalid_paths(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    ca_file = tmp_path / "ca.pem"
    ca_file.write_text("-----BEGIN CERTIFICATE-----\nTEST\n-----END CERTIFICATE-----\n", encoding="utf-8")
    resource = DatabaseResourceFactory.build(
        id="prod-pg",
        host="db.corp.example.com",
        docker_network="rowside-egress-prod-pg",
        transport="verify_full",
        ca_cert_file=Path("ca.pem"),
    )

    config = docker_database_worker_config(resource, image="rowside-pg-worker:local", ca_cert_host_path=ca_file)
    assert config["HostConfig"]["Mounts"] == [
        {
            "Type": "bind",
            "Source": str(ca_file.resolve()),
            "Target": CONTAINER_CA_CERT_PATH,
            "ReadOnly": True,
        }
    ]

    with pytest.raises(ValueError, match="host path is required"):
        docker_database_worker_config(resource, image="rowside-pg-worker:local")

    no_ca_resource = DatabaseResourceFactory.build(id="local-pg")
    with pytest.raises(ValueError, match="without ca_cert_file"):
        docker_database_worker_config(no_ca_resource, image="rowside-pg-worker:local", ca_cert_host_path=ca_file)

    with pytest.raises(ValueError, match="must be a file"):
        docker_database_worker_config(resource, image="rowside-pg-worker:local", ca_cert_host_path=tmp_path)

    with pytest.raises(FileNotFoundError):
        docker_database_worker_config(
            resource, image="rowside-pg-worker:local", ca_cert_host_path=tmp_path / "missing.pem"
        )

    original_is_symlink = Path.is_symlink
    monkeypatch.setattr(Path, "is_symlink", lambda self: True if self == ca_file else original_is_symlink(self))
    with pytest.raises(ValueError, match="symlink"):
        docker_database_worker_config(resource, image="rowside-pg-worker:local", ca_cert_host_path=ca_file)
