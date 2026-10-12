"""Check the Docker command's file access and resource contract."""

from pathlib import Path

import pytest

from slack_parquet_viewer.worker.container_runner import ContainerWorkerSession
from slack_parquet_viewer.worker.container_runtime import docker_worker_command
from slack_parquet_viewer.worker.session import MAX_TIMEOUT_SECONDS


def test_docker_command_constrains_one_file_and_private_scratch(tmp_path: Path) -> None:
    source = tmp_path / "orders.parquet"
    source.write_bytes(b"example")
    sibling = tmp_path / "private.txt"
    sibling.write_text("private", encoding="utf-8")

    command = docker_worker_command(source, image="worker:test", name="spv-test-1")

    assert command[:4] == ("docker", "run", "--rm", "-i")
    assert command[-1] == "worker:test"
    assert command.count("--mount") == 1
    assert command[command.index("--mount") + 1] == (
        f"type=bind,src={source.resolve()},dst=/input/source.parquet,readonly"
    )
    assert str(sibling) not in " ".join(command)
    for required in (
        "--name=spv-test-1",
        "--pull=never",
        "--platform=linux/amd64",
        "--network=none",
        "--memory=1g",
        "--memory-swap=1g",
        "--cpus=2",
        "--pids-limit=64",
        "--read-only",
        "--cap-drop=ALL",
        "--security-opt=no-new-privileges",
        "--log-driver=none",
        "--user=65532:65532",
    ):
        assert required in command
    assert command[command.index("--tmpfs") + 1] == "/scratch:rw,nosuid,noexec,size=256m,uid=65532,gid=65532"


def test_docker_command_rejects_a_directory_or_ambiguous_path(tmp_path: Path) -> None:
    with pytest.raises(ValueError, match="must be a file"):
        docker_worker_command(tmp_path, image="worker:test", name="spv-test-1")
    ambiguous = tmp_path / "order,other.parquet"
    ambiguous.write_bytes(b"example")
    with pytest.raises(ValueError, match="commas"):
        docker_worker_command(ambiguous, image="worker:test", name="spv-test-1")


@pytest.mark.parametrize("timeout_seconds", [0.0, -1.0, float("nan"), float("inf"), MAX_TIMEOUT_SECONDS + 1])
def test_container_session_rejects_invalid_deadlines(timeout_seconds: float) -> None:
    with pytest.raises(ValueError, match="at most 600 seconds"):
        ContainerWorkerSession(
            Path("unused.parquet"), tie_break_column="id", image="worker:test", timeout_seconds=timeout_seconds
        )
