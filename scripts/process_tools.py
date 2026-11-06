"""Start and stop related local demo servers as process groups."""

import os
import signal
import subprocess
import sys
from collections.abc import Mapping
from pathlib import Path


def spawn(command: list[str], *, cwd: Path, env: Mapping[str, str] | None = None) -> subprocess.Popen[bytes]:
    """Give a local server its own process group for reliable shutdown."""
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
    """Signal each server group, then reap the direct child processes."""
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
    """Read a valid TCP port or raise a clear configuration error."""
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
