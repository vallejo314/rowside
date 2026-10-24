"""Keep the database worker's Docker policy distinct from the offline file worker."""

from pathlib import Path

import pytest

from rowside.worker.container.runtime import docker_pg_worker_config, docker_worker_config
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
