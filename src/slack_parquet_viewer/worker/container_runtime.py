"""Build a constrained Docker command for an external worker supervisor."""

import re
from pathlib import Path

CONTAINER_SOURCE_PATH = "/input/source.parquet"
CONTAINER_SCRATCH_PATH = "/scratch"
DEFAULT_WORKER_IMAGE = "slack-parquet-worker:local"
WORKER_UID = 65532
WORKER_MEMORY = "1g"  # 1 GiB for the whole container, including tmpfs scratch.
WORKER_SCRATCH = "256m"  # 256 MiB of memory-backed private scratch.
CONTAINER_DUCKDB_MEMORY = "512MiB"  # Leave room for Python, DuckDB overhead, and scratch.
CONTAINER_DUCKDB_TEMP = "192MiB"  # Keep DuckDB spill below the 256 MiB scratch ceiling.


def docker_worker_command(source: Path, *, image: str, name: str) -> tuple[str, ...]:
    """Mount one trusted file and constrain a worker container's resources.

    The caller owns the Docker process, its deadline, and forced cleanup.

    Args:
        source: Trusted local Parquet file to mount read-only.
        image: Prebuilt worker image reference selected by the supervisor.
        name: Unique container name used for cancellation and cleanup.

    Returns:
        An argument vector for ``docker run`` without a shell.

    Raises:
        FileNotFoundError: If the source path does not exist.
        ValueError: If the source is not a file or an argument cannot be mounted safely.
    """
    path = source.resolve(strict=True)
    if not path.is_file():
        raise ValueError("Container source must be a file")
    if "," in str(path) or "\n" in str(path):
        raise ValueError("Container source path cannot contain commas or newlines")
    if not image or image.startswith("-"):
        raise ValueError("Container image reference is invalid")
    if not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9_.-]{0,62}", name):
        raise ValueError("Container name is invalid")

    return (
        "docker",
        "run",
        "--rm",
        "-i",
        f"--name={name}",
        "--pull=never",
        "--platform=linux/amd64",
        "--network=none",
        f"--memory={WORKER_MEMORY}",
        f"--memory-swap={WORKER_MEMORY}",
        "--cpus=2",
        "--pids-limit=64",
        "--read-only",
        "--cap-drop=ALL",
        "--security-opt=no-new-privileges",
        "--log-driver=none",
        f"--user={WORKER_UID}:{WORKER_UID}",
        f"--env=HOME={CONTAINER_SCRATCH_PATH}",
        f"--env=TMPDIR={CONTAINER_SCRATCH_PATH}",
        "--mount",
        f"type=bind,src={path},dst={CONTAINER_SOURCE_PATH},readonly",
        "--tmpfs",
        f"{CONTAINER_SCRATCH_PATH}:rw,nosuid,noexec,size={WORKER_SCRATCH},uid={WORKER_UID},gid={WORKER_UID}",
        image,
    )
