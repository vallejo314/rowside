"""Docker Engine container config builders and isolation constants for worker images.

Provides `docker_worker_config`, `docker_pg_worker_config`, and
`docker_database_worker_config`, along with the fixed mount paths
(`CONTAINER_*`), `DOCKER_STDOUT_STREAM`, default image names
(`DEFAULT_*_IMAGE`), and non-root `WORKER_UID` (65532). Every payload enforces
a read-only rootfs, up to 2 CPUs (capped to host CPU count), 64 PIDs, no swap,
dropped capabilities, `no-new-privileges`, `AutoRemove`, disabled Docker logs,
and bounded `nosuid,noexec` tmpfs mounts for `/scratch` and `/export`.
"""

import os
from pathlib import Path
from typing import Any

from rowside.domain.db_resource import DatabaseResource
from rowside.domain.worker_limits import MIB, WorkerLimits

CONTAINER_SOURCE_PATH = "/input/source"
CONTAINER_SCRATCH_PATH = "/scratch"
CONTAINER_EXPORT_PATH = "/export"
CONTAINER_CA_CERT_PATH = "/certs/ca.pem"
DOCKER_STDOUT_STREAM = 1
DEFAULT_WORKER_IMAGE = "rowside-worker:local"
DEFAULT_PG_WORKER_IMAGE = "rowside-pg-worker:local"
DEFAULT_STARROCKS_WORKER_IMAGE = "rowside-starrocks-worker:local"
WORKER_UID = 65532
_WORKER_NANO_CPUS = 2_000_000_000  # Two CPUs.
_WORKER_PIDS_LIMIT = 64


def docker_worker_config(source: Path, *, image: str, limits: WorkerLimits | None = None) -> dict[str, Any]:
    """Build a network-disabled file-worker container config mounting `source` read-only.

    Resolves `source` with `strict=True`, bind-mounts it at `/input/source`,
    sets `NetworkMode: "none"`, and applies the shared resource and isolation
    baseline with no published ports. `image` must be non-empty and not start
    with `-`; `limits` defaults to `WorkerLimits()`.

    Raises:
        FileNotFoundError: If `source` does not exist.
        ValueError: If `source` is not a regular file or `image` is invalid.
    """
    path = source.resolve(strict=True)
    if not path.is_file():
        raise ValueError("Container source must be a file")
    config = _base_worker_config(image=image, limits=limits)
    config["HostConfig"]["Mounts"] = [
        {"Type": "bind", "Source": str(path), "Target": CONTAINER_SOURCE_PATH, "ReadOnly": True}
    ]
    return config


def docker_pg_worker_config(
    resource: DatabaseResource,
    *,
    image: str = DEFAULT_PG_WORKER_IMAGE,
    limits: WorkerLimits | None = None,
    ca_cert_host_path: Path | None = None,
) -> dict[str, Any]:
    """Build a PostgreSQL worker config on `resource.docker_network`.

    Delegates to `docker_database_worker_config` after checking
    `resource.kind == "postgres"`.

    Raises:
        FileNotFoundError: If `ca_cert_host_path` does not exist.
        ValueError: If `resource.kind != "postgres"`, `image` is invalid,
            `ca_cert_host_path` is a symlink or not a regular file, or only one
            of `resource.ca_cert_file` and `ca_cert_host_path` is set.
    """
    if resource.kind != "postgres":
        raise ValueError("PostgreSQL worker requires a PostgreSQL resource")
    return docker_database_worker_config(resource, image=image, limits=limits, ca_cert_host_path=ca_cert_host_path)


def docker_database_worker_config(
    resource: DatabaseResource,
    *,
    image: str,
    limits: WorkerLimits | None = None,
    ca_cert_host_path: Path | None = None,
) -> dict[str, Any]:
    """Build a database worker config attached only to `resource.docker_network`.

    Applies the shared resource and isolation baseline. When `resource.ca_cert_file`
    is set, bind-mounts `ca_cert_host_path` read-only at `CONTAINER_CA_CERT_PATH`
    after verifying it is a regular non-symlink file. The host CA file contains
    public PEM certificates and must be readable by `WORKER_UID` (`65532:65532`,
    such as mode `0644`).

    Raises:
        FileNotFoundError: If `ca_cert_host_path` does not exist.
        ValueError: If `image` is invalid, `ca_cert_host_path` is a symlink or
            not a regular file, or only one of `resource.ca_cert_file` and
            `ca_cert_host_path` is set.
    """
    config = _base_worker_config(image=image, limits=limits)
    config["HostConfig"]["NetworkMode"] = resource.docker_network
    if resource.ca_cert_file is None and ca_cert_host_path is not None:
        raise ValueError("Unexpected CA certificate mount for a resource without ca_cert_file")
    if resource.ca_cert_file is not None and ca_cert_host_path is None:
        raise ValueError("Database resource CA certificate host path is required")
    if ca_cert_host_path is not None:
        if ca_cert_host_path.is_symlink():
            raise ValueError("Container CA certificate cannot be a symlink")
        path = ca_cert_host_path.resolve(strict=True)
        if not path.is_file():
            raise ValueError("Container CA certificate must be a file")
        config["HostConfig"]["Mounts"] = [
            {"Type": "bind", "Source": str(path), "Target": CONTAINER_CA_CERT_PATH, "ReadOnly": True}
        ]
    return config


def _base_worker_config(*, image: str, limits: WorkerLimits | None) -> dict[str, Any]:
    """Build common isolation and resource settings with networking disabled."""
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
            "NanoCpus": _worker_nano_cpus(),
            "PidsLimit": _WORKER_PIDS_LIMIT,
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


def _worker_nano_cpus() -> int:
    """Cap worker CPU quota at 2 CPUs without exceeding the host's available CPUs."""
    host_cpus = max(1, os.cpu_count() or 1)
    return min(_WORKER_NANO_CPUS, host_cpus * 1_000_000_000)
