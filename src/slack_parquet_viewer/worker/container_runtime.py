"""Build a constrained Docker Engine configuration for a worker container."""

from pathlib import Path
from typing import Any

CONTAINER_SOURCE_PATH = "/input/source.parquet"
CONTAINER_SCRATCH_PATH = "/scratch"
DEFAULT_WORKER_IMAGE = "slack-parquet-worker:local"
WORKER_UID = 65532
WORKER_MEMORY_BYTES = 1024 * 1024 * 1024  # 1 GiB for the container, including tmpfs scratch.
WORKER_SCRATCH = "256m"  # 256 MiB of memory-backed private scratch.
CONTAINER_DUCKDB_MEMORY = "512MiB"  # Leave room for Python, DuckDB overhead, and scratch.
CONTAINER_DUCKDB_TEMP = "192MiB"  # Keep DuckDB spill below the 256 MiB scratch ceiling.


def docker_worker_config(source: Path, *, image: str) -> dict[str, Any]:
    """Mount one trusted file and constrain a worker container's resources.

    Args:
        source: Trusted local Parquet file to mount read-only.
        image: Prebuilt worker image to run.

    Returns:
        A Docker Engine create-container payload with no published ports.

    Raises:
        FileNotFoundError: If the source path does not exist.
        ValueError: If the source is not a file or the image reference is invalid.
    """
    path = source.resolve(strict=True)
    if not path.is_file():
        raise ValueError("Container source must be a file")
    if not image or image.startswith("-"):
        raise ValueError("Container image reference is invalid")
    scratch_options = f"rw,nosuid,noexec,size={WORKER_SCRATCH},uid={WORKER_UID},gid={WORKER_UID}"

    return {
        "Image": image,
        "AttachStdin": True,
        "AttachStdout": True,
        "AttachStderr": False,
        "OpenStdin": True,
        "Tty": False,
        "User": f"{WORKER_UID}:{WORKER_UID}",
        "Env": [f"HOME={CONTAINER_SCRATCH_PATH}", f"TMPDIR={CONTAINER_SCRATCH_PATH}"],
        "HostConfig": {
            "AutoRemove": True,
            "NetworkMode": "none",
            "Memory": WORKER_MEMORY_BYTES,
            "MemorySwap": WORKER_MEMORY_BYTES,
            "NanoCpus": 2_000_000_000,  # Two CPUs.
            "PidsLimit": 64,
            "ReadonlyRootfs": True,
            "CapDrop": ["ALL"],
            "SecurityOpt": ["no-new-privileges"],
            "LogConfig": {"Type": "none"},
            "Tmpfs": {CONTAINER_SCRATCH_PATH: scratch_options},
            "Mounts": [{"Type": "bind", "Source": str(path), "Target": CONTAINER_SOURCE_PATH, "ReadOnly": True}],
        },
    }
