"""Place a Linux worker in a private IP network namespace."""

import os
import sys
from pathlib import Path
from typing import Protocol, cast


def isolate_linux_network() -> None:
    """Isolate the worker from the host's IP network interfaces.

    The worker creates user and network namespaces before reading its source.
    It maps its original UID and GID to themselves so approved file and scratch
    access remains available. This does not restrict filesystem paths or
    filesystem Unix sockets.

    Raises:
        OSError: If the host does not permit the namespace or ID mappings.
    """
    if sys.platform != "linux":
        raise OSError("Linux network namespaces are only available on Linux")

    linux_os = cast(_NamespaceOs, os)
    user_id = linux_os.getuid()
    group_id = linux_os.getgid()
    linux_os.unshare(linux_os.CLONE_NEWUSER | linux_os.CLONE_NEWNET)
    Path("/proc/self/uid_map").write_text(f"{user_id} {user_id} 1\n", encoding="ascii")
    Path("/proc/self/setgroups").write_text("deny\n", encoding="ascii")
    Path("/proc/self/gid_map").write_text(f"{group_id} {group_id} 1\n", encoding="ascii")


class _NamespaceOs(Protocol):
    CLONE_NEWUSER: int
    CLONE_NEWNET: int

    def getuid(self) -> int: ...

    def getgid(self) -> int: ...

    def unshare(self, flags: int) -> None: ...
