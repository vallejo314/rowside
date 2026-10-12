"""Check the Docker Engine configuration's file and resource contract."""

from pathlib import Path

import pytest

from slack_parquet_viewer.worker.container_runner import ContainerWorkerSession
from slack_parquet_viewer.worker.container_runtime import docker_worker_config
from slack_parquet_viewer.worker.session import MAX_TIMEOUT_SECONDS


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
    assert host["Memory"] == 1024 * 1024 * 1024  # 1 GiB container memory ceiling.
    assert host["MemorySwap"] == host["Memory"]
    assert host["NanoCpus"] == 2_000_000_000
    assert host["PidsLimit"] == 64
    assert host["ReadonlyRootfs"] is True
    assert host["CapDrop"] == ["ALL"]
    assert host["SecurityOpt"] == ["no-new-privileges"]
    assert host["LogConfig"] == {"Type": "none"}
    assert host["Tmpfs"] == {"/scratch": "rw,nosuid,noexec,size=256m,uid=65532,gid=65532"}
    assert host["Mounts"] == [
        {"Type": "bind", "Source": str(source.resolve()), "Target": "/input/source.parquet", "ReadOnly": True}
    ]
    assert str(sibling) not in str(config)


def test_docker_config_rejects_a_directory_and_preserves_structured_paths(tmp_path: Path) -> None:
    with pytest.raises(ValueError, match="must be a file"):
        docker_worker_config(tmp_path, image="worker:test")
    source = tmp_path / "order,other.parquet"
    source.write_bytes(b"example")
    config = docker_worker_config(source, image="worker:test")
    assert config["HostConfig"]["Mounts"][0]["Source"] == str(source.resolve())


@pytest.mark.parametrize("timeout_seconds", [0.0, -1.0, float("nan"), float("inf"), MAX_TIMEOUT_SECONDS + 1])
def test_container_session_rejects_invalid_deadlines(timeout_seconds: float) -> None:
    with pytest.raises(ValueError, match="at most 600 seconds"):
        ContainerWorkerSession(
            Path("unused.parquet"), tie_break_column="id", image="worker:test", timeout_seconds=timeout_seconds
        )
