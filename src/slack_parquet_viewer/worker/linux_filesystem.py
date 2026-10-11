"""Limit worker filesystem opens with Linux Landlock ABI 3 or newer.

The rules allow reads from the approved Parquet source and runtime roots,
including system library directories, and read/write access to private scratch.
They do not block metadata checks, directory changes, access through
preopened file descriptors, Unix socket resolution, or ioctl rights added
after ABI 3.
"""

import ctypes
import errno
import os
import platform
import sys
from pathlib import Path

_CREATE_RULESET = 444
_ADD_RULE = 445
_RESTRICT_SELF = 446
_CREATE_RULESET_VERSION = 1
_RULE_PATH_BENEATH = 1
_PR_SET_NO_NEW_PRIVS = 38
_MIN_LANDLOCK_ABI = 3

_FS_EXECUTE = 1 << 0
_FS_WRITE_FILE = 1 << 1
_FS_READ_FILE = 1 << 2
_FS_READ_DIR = 1 << 3
_FS_REMOVE_DIR = 1 << 4
_FS_REMOVE_FILE = 1 << 5
_FS_MAKE_DIR = 1 << 7
_FS_MAKE_REG = 1 << 8
_FS_REFER = 1 << 13
_FS_TRUNCATE = 1 << 14
_HANDLED_FS = (1 << 15) - 1  # All filesystem rights through Landlock ABI 3.
_RUNTIME_ACCESS = _FS_EXECUTE | _FS_READ_FILE | _FS_READ_DIR
_SCRATCH_ACCESS = (
    _FS_READ_FILE
    | _FS_READ_DIR
    | _FS_WRITE_FILE
    | _FS_TRUNCATE
    | _FS_REMOVE_DIR
    | _FS_REMOVE_FILE
    | _FS_MAKE_DIR
    | _FS_MAKE_REG
    | _FS_REFER
)


def restrict_linux_filesystem(source: Path, scratch: Path) -> None:
    """Allow worker reads from its source and runtime, and writes to scratch.

    Args:
        source: Resolved Parquet file assigned by the parent process.
        scratch: Private session directory assigned by the parent process.

    Raises:
        OSError: If this host cannot enforce the required Landlock rules.
        ValueError: If source or scratch has the wrong shape or scratch contains source.
    """
    if sys.platform != "linux" or platform.machine() != "x86_64":
        raise OSError("Landlock worker rules require Linux x86_64")
    source = source.resolve(strict=True)
    scratch = scratch.resolve(strict=True)
    if not source.is_file() or not scratch.is_dir():
        raise ValueError("Worker source must be a file and scratch must be a directory")
    if scratch in source.parents:
        raise ValueError("Worker scratch must not contain the source file")

    libc = ctypes.CDLL(None, use_errno=True)
    libc.syscall.restype = ctypes.c_long
    abi = _syscall(libc, _CREATE_RULESET, ctypes.c_void_p(), 0, _CREATE_RULESET_VERSION)
    if abi < _MIN_LANDLOCK_ABI:
        raise OSError(errno.ENOTSUP, "Landlock ABI 3 or newer is required")

    ruleset = _RulesetAttr(_HANDLED_FS)
    ruleset_fd = _syscall(libc, _CREATE_RULESET, ctypes.byref(ruleset), ctypes.sizeof(ruleset), 0)
    try:
        for path, access in _runtime_paths().items():
            _add_path_rule(libc, ruleset_fd, path, access)
        _add_path_rule(libc, ruleset_fd, source, _FS_READ_FILE)
        _add_path_rule(libc, ruleset_fd, scratch, _SCRATCH_ACCESS)
        if libc.prctl(_PR_SET_NO_NEW_PRIVS, 1, 0, 0, 0) != 0:
            code = ctypes.get_errno()
            raise OSError(code, "Could not set no_new_privs")
        _syscall(libc, _RESTRICT_SELF, ruleset_fd, 0)
    finally:
        os.close(ruleset_fd)


class _RulesetAttr(ctypes.Structure):
    _fields_ = [("handled_access_fs", ctypes.c_uint64)]


class _PathBeneathAttr(ctypes.Structure):
    _pack_ = 1
    _fields_ = [("allowed_access", ctypes.c_uint64), ("parent_fd", ctypes.c_int32)]


def _runtime_paths() -> dict[Path, int]:
    """Allow installed code and system libraries without opening the data directory."""
    roots = (Path(sys.prefix), Path(sys.base_prefix), Path(__file__).parent.parent)
    paths: dict[Path, int] = {}
    for root in roots:
        resolved = root.resolve(strict=True)
        if resolved == Path("/"):
            raise OSError("Refusing filesystem root as a worker runtime path")
        paths[resolved] = _RUNTIME_ACCESS
    optional = (
        "/lib",
        "/lib64",
        "/usr/lib",
        "/usr/lib64",
        "/usr/local/lib",
        "/usr/share/zoneinfo",
        "/etc/ld.so.cache",
        "/etc/localtime",
        "/dev/null",
        "/dev/urandom",
        "/proc/meminfo",
        "/proc/cpuinfo",
    )
    for name in optional:
        path = Path(name)
        if path.exists():
            resolved = path.resolve(strict=True)
            paths[resolved] = _RUNTIME_ACCESS if resolved.is_dir() else _FS_READ_FILE
    return paths


def _add_path_rule(libc: ctypes.CDLL, ruleset_fd: int, path: Path, access: int) -> None:
    """Grant one path's rights, then close its rule-construction descriptor."""
    path_fd = os.open(path, os.O_RDONLY)
    try:
        rule = _PathBeneathAttr(access, path_fd)
        _syscall(libc, _ADD_RULE, ruleset_fd, _RULE_PATH_BENEATH, ctypes.byref(rule), 0)
    finally:
        os.close(path_fd)


def _syscall(libc: ctypes.CDLL, number: int, *args: object) -> int:
    """Raise the kernel errno when a Landlock syscall fails."""
    result: int = libc.syscall(number, *args)
    if result < 0:
        code = ctypes.get_errno()
        raise OSError(code, os.strerror(code))
    return result
