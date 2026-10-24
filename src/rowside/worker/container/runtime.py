"""Build a constrained Docker Engine configuration for a worker container."""

from pathlib import Path
from typing import Any

from rowside.domain.db_resource import DatabaseResource
from rowside.domain.worker_limits import MIB, WorkerLimits

CONTAINER_SOURCE_PATH = "/input/source"
CONTAINER_SCRATCH_PATH = "/scratch"
CONTAINER_EXPORT_PATH = "/export"
DEFAULT_WORKER_IMAGE = "rowside-worker:local"
DEFAULT_PG_WORKER_IMAGE = "rowside-pg-worker:local"
DEFAULT_STARROCKS_WORKER_IMAGE = "rowside-starrocks-worker:local"
WORKER_UID = 65532


def docker_worker_config(source: Path, *, image: str, limits: WorkerLimits | None = None) -> dict[str, Any]:
    """Mount one trusted file and constrain a worker container's resources.

    Args:
        source: Trusted local file to mount read-only.
        image: Prebuilt worker image to run.
        limits: Memory, scratch, and export bounds for this worker.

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
    limits = limits if limits is not None else WorkerLimits()
    mount_options = f"rw,nosuid,noexec,uid={WORKER_UID},gid={WORKER_UID}"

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
            "Memory": limits.memory_mib * MIB,
            "MemorySwap": limits.memory_mib * MIB,
            "NanoCpus": 2_000_000_000,  # Two CPUs.
            "PidsLimit": 64,
            "ReadonlyRootfs": True,
            "CapDrop": ["ALL"],
            "SecurityOpt": ["no-new-privileges"],
            "LogConfig": {"Type": "none"},
            "Tmpfs": {
                CONTAINER_SCRATCH_PATH: f"{mount_options},size={limits.scratch_mib}m",
                CONTAINER_EXPORT_PATH: f"{mount_options},size={limits.max_export_mib}m",
            },
            "Mounts": [{"Type": "bind", "Source": str(path), "Target": CONTAINER_SOURCE_PATH, "ReadOnly": True}],
        },
    }


def docker_pg_worker_config(
    resource: DatabaseResource, *, image: str = DEFAULT_PG_WORKER_IMAGE, limits: WorkerLimits | None = None
) -> dict[str, Any]:
    """Reject non-PostgreSQL resources before building a PostgreSQL worker."""
    if resource.kind != "postgres":
        raise ValueError("PostgreSQL worker requires a PostgreSQL resource")
    return docker_database_worker_config(resource, image=image, limits=limits)


def docker_database_worker_config(
    resource: DatabaseResource, *, image: str, limits: WorkerLimits | None = None
) -> dict[str, Any]:
    """Constrain one database worker to its provisioned network."""
    if not image or image.startswith("-"):
        raise ValueError("Container image reference is invalid")
    limits = limits if limits is not None else WorkerLimits()
    mount_options = f"rw,nosuid,noexec,uid={WORKER_UID},gid={WORKER_UID}"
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
            "NetworkMode": resource.docker_network,
            "Memory": limits.memory_mib * MIB,
            "MemorySwap": limits.memory_mib * MIB,
            "NanoCpus": 2_000_000_000,
            "PidsLimit": 64,
            "ReadonlyRootfs": True,
            "CapDrop": ["ALL"],
            "SecurityOpt": ["no-new-privileges"],
            "LogConfig": {"Type": "none"},
            "Tmpfs": {
                CONTAINER_SCRATCH_PATH: f"{mount_options},size={limits.scratch_mib}m",
                CONTAINER_EXPORT_PATH: f"{mount_options},size={limits.max_export_mib}m",
            },
        },
    }
