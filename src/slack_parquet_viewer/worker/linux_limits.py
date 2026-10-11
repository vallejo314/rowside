"""Apply Linux resource limits before a Parquet worker accepts requests."""

import sys
from importlib import import_module
from typing import Protocol, cast

MAX_ADDRESS_SPACE_BYTES = 1024 * 1024 * 1024  # 1 GiB of process virtual address space.
MAX_CPU_SECONDS = 600  # 10 minutes of cumulative CPU time per worker process.


def apply_linux_worker_limits(
    *,
    address_space_bytes: int = MAX_ADDRESS_SPACE_BYTES,
    cpu_seconds: int = MAX_CPU_SECONDS,
) -> None:
    """Set hard address-space and CPU limits without relaxing inherited limits.

    The address-space limit is not an RSS cap or a process-tree memory limit.
    These limits do not isolate files or network access.

    Args:
        address_space_bytes: Maximum virtual address space for this process.
        cpu_seconds: Maximum cumulative CPU time for this process.

    Raises:
        OSError: If called outside Linux or the kernel rejects a limit.
        ValueError: If either requested limit is not positive.
    """
    if sys.platform != "linux":
        raise OSError("Linux resource limits are only available on Linux")
    if address_space_bytes <= 0 or cpu_seconds <= 0:
        raise ValueError("Worker resource limits must be positive")

    resource = cast(_ResourceApi, import_module("resource"))
    _set_hard_limit(resource, resource.RLIMIT_AS, address_space_bytes)
    _set_hard_limit(resource, resource.RLIMIT_CPU, cpu_seconds)


class _ResourceApi(Protocol):
    RLIMIT_AS: int
    RLIMIT_CPU: int
    RLIM_INFINITY: int

    def getrlimit(self, resource_id: int) -> tuple[int, int]: ...

    def setrlimit(self, resource_id: int, limits: tuple[int, int]) -> None: ...


def _set_hard_limit(resource: _ResourceApi, resource_id: int, requested: int) -> None:
    """Lower both limits to the strictest inherited or requested value."""
    inherited_soft, inherited_hard = resource.getrlimit(resource_id)
    candidates = [requested]
    if inherited_soft != resource.RLIM_INFINITY:
        candidates.append(inherited_soft)
    if inherited_hard != resource.RLIM_INFINITY:
        candidates.append(inherited_hard)
    effective = min(candidates)
    resource.setrlimit(resource_id, (effective, effective))
