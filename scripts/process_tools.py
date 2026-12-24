"""Cross-platform process-group lifecycle and port parsing helpers for local demo launchers.

Provides `spawn`, `stop`, `port_from_env`, and `SIGINT_EXIT_CODE` so
multi-server dev scripts start and tear down child trees together on Windows
and POSIX.
"""

import os
import signal
import subprocess
import sys
from collections.abc import Mapping
from pathlib import Path

SIGINT_EXIT_CODE = 128 + signal.SIGINT


def spawn(command: list[str], *, cwd: Path, env: Mapping[str, str] | None = None) -> subprocess.Popen[bytes]:
    """Start `command` in its own process group with `stdin` redirected to `DEVNULL`.

    Uses `CREATE_NEW_PROCESS_GROUP` on Windows and `start_new_session=True` on
    POSIX so `stop()` can signal the full child process tree.
    """
    if sys.platform == "win32":
        creationflags = subprocess.CREATE_NEW_PROCESS_GROUP
    else:
        creationflags = 0
    return subprocess.Popen(
        command,
        cwd=cwd,
        env=env,
        stdin=subprocess.DEVNULL,
        creationflags=creationflags,
        start_new_session=sys.platform != "win32",
    )


def stop(processes: list[subprocess.Popen[bytes]]) -> None:
    """Signal each process group to shut down, wait up to 5 s, then force-kill stragglers.

    Sends `CTRL_BREAK_EVENT` on Windows or `SIGTERM` to the process group on
    POSIX, falling back to `terminate()` on `OSError` if the child is still
    alive. Timed-out processes escalate to `taskkill /T /F` on Windows or
    `SIGKILL` on POSIX before each child is reaped.
    """
    for process in processes:
        try:
            if sys.platform == "win32":
                # Popen.send_signal skips an exited leader even if its children remain.
                os.kill(process.pid, signal.CTRL_BREAK_EVENT)
            else:
                os.killpg(process.pid, signal.SIGTERM)
        except ProcessLookupError:
            pass
        except OSError:
            if process.poll() is None:
                process.terminate()
    for process in processes:
        try:
            process.wait(timeout=5)
        except subprocess.TimeoutExpired:
            _kill_group(process)
            process.wait()


def port_from_env(name: str, default: int, values: Mapping[str, str] | None = None) -> int:
    """Parse a TCP port in `1..65535` from `values` (or `os.environ`), falling back to `default` when unset.

    Raises:
        ValueError: If the configured value is not an integer in `1..65535`.
    """
    source = os.environ if values is None else values
    value = source.get(name, str(default))
    try:
        port = int(value)
    except ValueError as error:
        raise ValueError(f"{name} must be an integer from 1 to 65535") from error
    if not 1 <= port <= 65535:
        raise ValueError(f"{name} must be an integer from 1 to 65535")
    return port


def _kill_group(process: subprocess.Popen[bytes]) -> None:
    """Escalate a timed-out server to group or tree termination."""
    if sys.platform == "win32":
        result = subprocess.run(["taskkill", "/PID", str(process.pid), "/T", "/F"], capture_output=True)
        # The parent can exit between the timeout and taskkill finding it.
        if result.returncode and process.poll() is None:
            result.check_returncode()
    else:
        try:
            os.killpg(process.pid, signal.SIGKILL)
        except ProcessLookupError:
            pass
