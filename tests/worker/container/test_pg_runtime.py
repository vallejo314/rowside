"""Keep the database worker's Docker policy distinct from the offline file worker."""

from pathlib import Path

import pytest

from rowside.domain.db_resource import DatabaseResource
from rowside.worker.container.runtime import docker_pg_worker_config, docker_worker_config


def test_database_worker_has_only_provisioned_network_and_no_secret_in_docker_config(tmp_path: Path) -> None:
    resource = DatabaseResource(
        id="demo-analytics",
        label="Demo Analytics",
        team_id="T123",
        allowed_user_ids=frozenset({"U123"}),
        host="db",
        port=5432,
        database="rowside_demo",
        username="rowside_reader",
        password_file=Path("reader.secret"),
        docker_network="rowside-pg-demo_database",
        transport="isolated_local",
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
    with pytest.raises(ValueError, match="PostgreSQL resource"):
        docker_pg_worker_config(resource)
