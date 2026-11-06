"""Test cleanup after a process-group leader exits before its child."""

import signal
import subprocess
import sys
import time
from pathlib import Path
from types import FrameType

from scripts.process_tools import spawn, stop


def main() -> None:
    """Run a bounded child process, a short-lived leader, or the cleanup check."""
    mode, directory = sys.argv[1:]
    root = Path(directory)
    if mode == "child":
        _run_child(root)
        return
    if mode == "leader":
        subprocess.Popen([sys.executable, __file__, "child", str(root)])
        _wait_for(root / "ready")
        return

    leader = spawn([sys.executable, __file__, "leader", str(root)], cwd=Path.cwd())
    try:
        assert leader.wait(timeout=5) == 0
        stop([leader])
        _wait_for(root / "signaled", timeout=2)
    finally:
        (root / "release").touch()
        if leader.poll() is None:
            leader.kill()
        leader.wait(timeout=5)
        _wait_for(root / "done", timeout=11)


def _run_child(root: Path) -> None:
    def record_signal(_signum: int, _frame: FrameType | None) -> None:
        (root / "signaled").touch()
        raise SystemExit(0)

    signal.signal(signal.SIGBREAK if sys.platform == "win32" else signal.SIGTERM, record_signal)
    try:
        (root / "ready").touch()
        # A failed controller must not leave the test child running.
        deadline = time.monotonic() + 10
        while not (root / "release").exists() and time.monotonic() < deadline:
            time.sleep(0.02)
    finally:
        (root / "done").touch()


def _wait_for(path: Path, timeout: float = 5) -> None:
    deadline = time.monotonic() + timeout
    while not path.exists():
        if time.monotonic() >= deadline:
            raise TimeoutError(f"The test process did not create {path.name}")
        time.sleep(0.02)


if __name__ == "__main__":
    main()
