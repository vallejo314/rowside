"""Run the local demo servers and stop their process groups together."""

import argparse
import os
import shutil
import signal
import subprocess
import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
FRONTEND = ROOT / "frontend"
DEFAULT_API_PORT = 8000
DEFAULT_FRONTEND_PORT = 5173


def main() -> int:
    """Run one or both dev servers until interrupted or one exits.

    Returns:
        A nonzero status if a server exits or the user interrupts it.
    """
    parser = argparse.ArgumentParser(description="Run the local web demo")
    parser.add_argument("server", choices=("api", "frontend", "both"))
    server = parser.parse_args().server
    try:
        api_port = _port_from_env("API_WEB_DEMO_PORT", DEFAULT_API_PORT)
        frontend_port = _port_from_env("FRONTEND_WEB_DEMO_PORT", DEFAULT_FRONTEND_PORT)
    except ValueError as error:
        parser.error(str(error))
    if server == "both" and api_port == frontend_port:
        parser.error("API_WEB_DEMO_PORT and FRONTEND_WEB_DEMO_PORT must differ")
    processes: list[subprocess.Popen[bytes]] = []
    api_process: subprocess.Popen[bytes] | None = None
    try:
        if server in ("api", "both"):
            api_process = _start_api(api_port)
            processes.append(api_process)
            source_state = _python_source_state()
        if server in ("frontend", "both"):
            processes.append(_start_frontend())
        if server == "both":
            print(f"Demo: http://127.0.0.1:{frontend_port}/ (Ctrl+C stops both servers)", flush=True)
            print("Open that URL in a browser. The Slack shortcut uses a separate Socket Mode demo.", flush=True)
        while True:
            for process in processes:
                status = process.poll()
                if status is not None:
                    return status if status != 0 else 1
            if api_process is not None:
                current_state = _python_source_state()
                if current_state != source_state:
                    print("Python source changed; restarting the API", flush=True)
                    _stop([api_process])
                    api_process = _start_api(api_port)
                    processes[0] = api_process
                    source_state = current_state
            time.sleep(0.5)
    except KeyboardInterrupt:
        return 130
    finally:
        _stop(processes)


def _start_api(port: int) -> subprocess.Popen[bytes]:
    """Start Uvicorn with an event loop that can spawn row workers on Windows."""
    return _spawn(
        [
            sys.executable,
            "-m",
            "uvicorn",
            "slack_parquet_viewer.demo.server:app",
            "--host",
            "127.0.0.1",
            "--port",
            str(port),
        ],
        cwd=ROOT,
    )


def _start_frontend() -> subprocess.Popen[bytes]:
    """Start Vite directly so shutdown does not leave an npm wrapper behind."""
    node = shutil.which("node")
    entry = FRONTEND / "node_modules" / "vite" / "bin" / "vite.js"
    if node is None or not entry.is_file():
        raise RuntimeError("Frontend dependencies are missing; run 'pixi run -e dev frontend-install'")
    return _spawn([node, str(entry)], cwd=FRONTEND)


def _spawn(command: list[str], *, cwd: Path) -> subprocess.Popen[bytes]:
    """Give each server a process group that the launcher can stop."""
    creationflags = 0
    if sys.platform == "win32":
        creationflags = subprocess.CREATE_NEW_PROCESS_GROUP
    return subprocess.Popen(
        command,
        cwd=cwd,
        stdin=subprocess.DEVNULL,
        creationflags=creationflags,
        start_new_session=sys.platform != "win32",
    )


def _python_source_state() -> dict[Path, int]:
    """Snapshot Python file mtimes so the launcher can restart the API on edits."""
    return {path: path.stat().st_mtime_ns for path in (ROOT / "src").rglob("*.py")}


def _port_from_env(name: str, default: int) -> int:
    """Read a valid TCP port or raise a clear configuration error."""
    value = os.environ.get(name, str(default))
    try:
        port = int(value)
    except ValueError as error:
        raise ValueError(f"{name} must be an integer from 1 to 65535") from error
    if not 1 <= port <= 65535:
        raise ValueError(f"{name} must be an integer from 1 to 65535")
    return port


def _stop(processes: list[subprocess.Popen[bytes]]) -> None:
    """Signal each server group, then reap the direct child processes."""
    for process in processes:
        if process.poll() is not None:
            continue
        try:
            if sys.platform == "win32":
                process.send_signal(signal.CTRL_BREAK_EVENT)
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
            process.kill()
            process.wait()


if __name__ == "__main__":
    raise SystemExit(main())
