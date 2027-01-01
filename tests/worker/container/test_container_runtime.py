"""Check the Docker Engine configuration's file and resource contract."""

import os
from pathlib import Path

import pytest

from rowside.domain.worker_limits import WorkerLimits
from rowside.worker.container.runner import ContainerWorkerSession
from rowside.worker.container.runtime import docker_worker_config
from rowside.worker.session import MAX_TIMEOUT_SECONDS


def test_docker_config_constrains_one_file_and_private_scratch(tmp_path: Path) -> None:
    source = tmp_path / "orders.parquet"
    source.write_bytes(b"example")
    sibling = tmp_path / "private.txt"
    sibling.write_text("private", encoding="utf-8")

    config = docker_worker_config(source, image="worker:test")
    host = config["HostConfig"]

    assert config["Image"] == "worker:test"
    assert config["User"] == "65532:65532"
    assert config["OpenStdin"] is True
    assert config["Tty"] is False
    assert host["AutoRemove"] is True
    assert host["NetworkMode"] == "none"
    assert host["Memory"] == 1332 * 1024 * 1024  # About 1.3 GiB container memory ceiling.
    assert host["MemorySwap"] == host["Memory"]
    assert host["NanoCpus"] == min(2_000_000_000, max(1, os.cpu_count() or 1) * 1_000_000_000)
    assert host["PidsLimit"] == 64
    assert host["ReadonlyRootfs"] is True
    assert host["CapDrop"] == ["ALL"]
    assert host["SecurityOpt"] == ["no-new-privileges"]
    assert host["LogConfig"] == {"Type": "none"}
    assert host["Tmpfs"] == {
        "/scratch": "rw,nosuid,noexec,uid=65532,gid=65532,size=256m",
        "/export": "rw,nosuid,noexec,uid=65532,gid=65532,size=32m",
    }
    assert host["Mounts"] == [
        {"Type": "bind", "Source": str(source.resolve()), "Target": "/input/source", "ReadOnly": True}
    ]
    assert str(sibling) not in str(config)


def test_docker_config_rejects_a_directory_and_preserves_structured_paths(tmp_path: Path) -> None:
    with pytest.raises(ValueError, match="must be a file"):
        docker_worker_config(tmp_path, image="worker:test")
    source = tmp_path / "order,other.parquet"
    source.write_bytes(b"example")
    config = docker_worker_config(source, image="worker:test")
    assert config["HostConfig"]["Mounts"][0]["Source"] == str(source.resolve())


def test_docker_config_scales_with_server_worker_limits(tmp_path: Path) -> None:
    source = tmp_path / "orders.parquet"
    source.write_bytes(b"example")
    limits = WorkerLimits(max_export_mib=128, memory_mib=2048, scratch_mib=384)
    config = docker_worker_config(source, image="worker:test", limits=limits)
    host = config["HostConfig"]
    assert host["Memory"] == 2048 * 1024 * 1024
    assert "size=384m" in host["Tmpfs"]["/scratch"]
    assert "size=128m" in host["Tmpfs"]["/export"]


@pytest.mark.parametrize("timeout_seconds", [0.0, -1.0, float("nan"), float("inf"), MAX_TIMEOUT_SECONDS + 1])
def test_container_session_rejects_invalid_deadlines(timeout_seconds: float) -> None:
    with pytest.raises(ValueError, match="at most 600 seconds"):
        ContainerWorkerSession(Path("unused.parquet"), image="worker:test", timeout_seconds=timeout_seconds)


@pytest.mark.parametrize(
    ("host_cpus", "expected_nano_cpus"),
    [(1, 1_000_000_000), (2, 2_000_000_000), (8, 2_000_000_000), (None, 1_000_000_000)],
)
def test_docker_config_caps_worker_cpus_to_host_capacity(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, host_cpus: int | None, expected_nano_cpus: int
) -> None:
    source = tmp_path / "orders.parquet"
    source.write_bytes(b"example")
    monkeypatch.setattr(os, "cpu_count", lambda: host_cpus)

    config = docker_worker_config(source, image="worker:test")

    assert config["HostConfig"]["NanoCpus"] == expected_nano_cpus
