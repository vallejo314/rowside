"""Windows Job Object support for limiting row-worker memory."""

import ctypes
import sys
from ctypes import wintypes

MAX_JOB_MEMORY_BYTES = 1024 * 1024 * 1024  # 1 GiB of committed memory across the worker job.
_JOB_OBJECT_EXTENDED_LIMIT_INFORMATION = 9
_JOB_OBJECT_LIMIT_JOB_MEMORY = 0x00000200
_JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE = 0x00002000
_PROCESS_SET_QUOTA = 0x0100
_PROCESS_TERMINATE = 0x0001


class WindowsWorkerJob:
    """Limit a worker job's committed memory until its handle closes.

    Allocations that exceed the cap can fail without terminating the worker.
    """

    def __init__(self, memory_limit_bytes: int = MAX_JOB_MEMORY_BYTES) -> None:
        """Create a non-inheritable job with a committed-memory limit.

        Args:
            memory_limit_bytes: Maximum committed memory for all processes in the job.

        Raises:
            OSError: If Windows cannot create or configure the job.
            ValueError: If the limit is not positive.
        """
        if memory_limit_bytes <= 0:
            raise ValueError("Worker job memory limit must be positive")
        self._kernel32: ctypes.CDLL
        if sys.platform != "win32":
            raise OSError("Windows Job Objects are only available on Windows")

        self._kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
        _configure_api(self._kernel32)
        self._handle: int | None = self._kernel32.CreateJobObjectW(None, None)
        if not self._handle:
            raise _last_error("Could not create worker job")
        try:
            limits = _JobObjectExtendedLimitInformation()
            limits.BasicLimitInformation.LimitFlags = _JOB_OBJECT_LIMIT_JOB_MEMORY | _JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE
            limits.JobMemoryLimit = memory_limit_bytes
            if not self._kernel32.SetInformationJobObject(
                self._handle,
                _JOB_OBJECT_EXTENDED_LIMIT_INFORMATION,
                ctypes.byref(limits),
                ctypes.sizeof(limits),
            ):
                raise _last_error("Could not limit worker job memory")
        except BaseException:
            self.close()
            raise

    def attach(self, process_id: int) -> None:
        """Attach the new worker before sending it any data or row requests.

        Raises:
            OSError: If Windows cannot open or assign the process to this job.
        """
        handle = self._handle
        if handle is None:
            raise OSError("Worker job is closed")
        process = self._kernel32.OpenProcess(_PROCESS_SET_QUOTA | _PROCESS_TERMINATE, False, process_id)
        if not process:
            raise _last_error("Could not open worker process")
        try:
            if not self._kernel32.AssignProcessToJobObject(handle, process):
                raise _last_error("Could not assign worker to its job")
        finally:
            self._kernel32.CloseHandle(process)

    def close(self) -> None:
        """Close the job handle, terminating any processes still in the job."""
        handle = self._handle
        self._handle = None
        if handle is not None and not self._kernel32.CloseHandle(handle):
            raise _last_error("Could not close worker job")


class _JobObjectBasicLimitInformation(ctypes.Structure):
    _fields_ = [
        ("PerProcessUserTimeLimit", ctypes.c_int64),
        ("PerJobUserTimeLimit", ctypes.c_int64),
        ("LimitFlags", wintypes.DWORD),
        ("MinimumWorkingSetSize", ctypes.c_size_t),
        ("MaximumWorkingSetSize", ctypes.c_size_t),
        ("ActiveProcessLimit", wintypes.DWORD),
        ("Affinity", ctypes.c_size_t),
        ("PriorityClass", wintypes.DWORD),
        ("SchedulingClass", wintypes.DWORD),
    ]


class _IoCounters(ctypes.Structure):
    _fields_ = [
        ("ReadOperationCount", ctypes.c_uint64),
        ("WriteOperationCount", ctypes.c_uint64),
        ("OtherOperationCount", ctypes.c_uint64),
        ("ReadTransferCount", ctypes.c_uint64),
        ("WriteTransferCount", ctypes.c_uint64),
        ("OtherTransferCount", ctypes.c_uint64),
    ]


class _JobObjectExtendedLimitInformation(ctypes.Structure):
    _fields_ = [
        ("BasicLimitInformation", _JobObjectBasicLimitInformation),
        ("IoInfo", _IoCounters),
        ("ProcessMemoryLimit", ctypes.c_size_t),
        ("JobMemoryLimit", ctypes.c_size_t),
        ("PeakProcessMemoryUsed", ctypes.c_size_t),
        ("PeakJobMemoryUsed", ctypes.c_size_t),
    ]


def _configure_api(kernel32: ctypes.CDLL) -> None:
    """Declare handle widths explicitly so 64-bit handles are not truncated."""
    kernel32.CreateJobObjectW.argtypes = [ctypes.c_void_p, wintypes.LPCWSTR]
    kernel32.CreateJobObjectW.restype = wintypes.HANDLE
    kernel32.SetInformationJobObject.argtypes = [wintypes.HANDLE, ctypes.c_int, ctypes.c_void_p, wintypes.DWORD]
    kernel32.SetInformationJobObject.restype = wintypes.BOOL
    kernel32.OpenProcess.argtypes = [wintypes.DWORD, wintypes.BOOL, wintypes.DWORD]
    kernel32.OpenProcess.restype = wintypes.HANDLE
    kernel32.AssignProcessToJobObject.argtypes = [wintypes.HANDLE, wintypes.HANDLE]
    kernel32.AssignProcessToJobObject.restype = wintypes.BOOL
    kernel32.CloseHandle.argtypes = [wintypes.HANDLE]
    kernel32.CloseHandle.restype = wintypes.BOOL


def _last_error(message: str) -> OSError:
    """Preserve the Windows error code when a Job Object call fails."""
    if sys.platform != "win32":
        return OSError(message)
    return OSError(ctypes.get_last_error(), message)
