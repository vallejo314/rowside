"""Test cleanup after a process-group leader exits before its child."""

import signal
import subprocess
import sys
import time
from pathlib import Path
from types import FrameType

from scripts.process_tools import spawn, stop

if sys.platform == "win32":
    import msvcrt
else:
    import fcntl


def main() -> None:
    """Run a bounded process tree or check cleanup of that tree."""
    mode, directory = sys.argv[1:]
    root = Path(directory)
    stubborn = mode.endswith("-stubborn")
    if mode.startswith("child"):
        _run_child(root, stubborn=stubborn)
        return
    if mode.startswith("leader"):
        if stubborn:
            signal.signal(signal.SIGBREAK if sys.platform == "win32" else signal.SIGTERM, signal.SIG_IGN)
        child_mode = "child-stubborn" if stubborn else "child"
        subprocess.Popen([sys.executable, __file__, child_mode, str(root)])
        _wait_for(root / "ready")
        if stubborn:
            _wait_for(root / "release", timeout=15)
        return

    leader_mode = "leader-stubborn" if stubborn else "leader"
    leader = spawn([sys.executable, __file__, leader_mode, str(root)], cwd=Path.cwd())
    try:
        if stubborn:
            _wait_for(root / "ready")
            assert not _child_lock_released(root)
        else:
            assert leader.wait(timeout=5) == 0
        stop([leader])
        if stubborn:
            _wait_for_child_exit(root, timeout=2)
            assert not (root / "done").exists(), "The test child exited normally instead of being force-terminated"
        else:
            _wait_for(root / "signaled", timeout=2)
    finally:
        (root / "release").touch()
        if leader.poll() is None:
            leader.kill()
        leader.wait(timeout=5)
        if stubborn:
            _wait_for_child_exit(root, timeout=16)
        else:
            _wait_for(root / "done", timeout=11)


def _run_child(root: Path, *, stubborn: bool) -> None:
    def record_signal(_signum: int, _frame: FrameType | None) -> None:
        (root / "signaled").touch()
        raise SystemExit(0)

    signal.signal(
        signal.SIGBREAK if sys.platform == "win32" else signal.SIGTERM,
        signal.SIG_IGN if stubborn else record_signal,
    )
    lock = (root / "child.lock").open("w+b")
    try:
        lock.write(b"x")
        lock.flush()
        lock.seek(0)
        _lock_file(lock.fileno())
        (root / "ready").touch()
        # A failed controller must not leave the test child running.
        deadline = time.monotonic() + 15
        while not (root / "release").exists() and time.monotonic() < deadline:
            time.sleep(0.02)
    finally:
        # Publish normal exit while the lock is held so observers cannot confuse it with a force-kill.
        (root / "done").touch()
        lock.close()


def _wait_for_child_exit(root: Path, timeout: float) -> None:
    deadline = time.monotonic() + timeout
    while not _child_lock_released(root):
        if time.monotonic() >= deadline:
            raise TimeoutError("The descendant survived the shutdown timeout")
        time.sleep(0.02)


def _child_lock_released(root: Path) -> bool:
    """Observe child exit even when a force-kill skips its finally block."""
    with (root / "child.lock").open("r+b") as lock:
        try:
            _lock_file(lock.fileno())
        except OSError:
            return False
    return True


def _lock_file(descriptor: int) -> None:
    if sys.platform == "win32":
        msvcrt.locking(descriptor, msvcrt.LK_NBLCK, 1)
    else:
        fcntl.flock(descriptor, fcntl.LOCK_EX | fcntl.LOCK_NB)


def _wait_for(path: Path, timeout: float = 5) -> None:
    deadline = time.monotonic() + timeout
    while not path.exists():
        if time.monotonic() >= deadline:
            raise TimeoutError(f"The test process did not create {path.name}")
        time.sleep(0.02)


if __name__ == "__main__":
    main()
