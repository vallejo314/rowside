"""Local web demo launcher for the FastAPI backend and Vite dev server.

Runs `api`, `frontend`, or `both` in managed process groups, restarts the API
when Python files under `src/` change, and stops all child trees together.
"""

import argparse
import shutil
import subprocess
import sys
import time
from pathlib import Path

from rowside.runtime_environment import load_environment
from scripts.process_tools import SIGINT_EXIT_CODE, port_from_env, spawn, stop

ROOT = Path(__file__).resolve().parent.parent
FRONTEND = ROOT / "frontend"
DEFAULT_API_PORT = 8000
DEFAULT_FRONTEND_PORT = 5173


def main() -> int:
    """Run `api`, `frontend`, or `both` dev servers until interrupted or one exits.

    Reads `ROWSIDE_DEMO_API_PORT` (default `8000`) and
    `ROWSIDE_DEMO_FRONTEND_PORT` (default `5173`), exiting via `parser.error`
    on invalid settings or colliding ports in `both` mode. Exports both ports
    to child processes so frontend `.env` files cannot override them, and polls
    `src/**/*.py` mtimes every 0.5 s to restart Uvicorn on edits. Starts Vite
    directly via `node` (raising `RuntimeError` if `node` or
    `frontend/node_modules/vite/bin/vite.js` is missing).

    Returns `130` on `KeyboardInterrupt` or the exiting server's nonzero status
    (mapping exit `0` to `1`), stopping all child process groups in `finally`.
    """
    parser = argparse.ArgumentParser(description="Run the local web demo")
    parser.add_argument("server", choices=("api", "frontend", "both"))
    server = parser.parse_args().server
    try:
        env = load_environment(ROOT)
        api_port = port_from_env("ROWSIDE_DEMO_API_PORT", DEFAULT_API_PORT, env)
        frontend_port = port_from_env("ROWSIDE_DEMO_FRONTEND_PORT", DEFAULT_FRONTEND_PORT, env)
    except ValueError as error:
        parser.error(str(error))
    if server == "both" and api_port == frontend_port:
        parser.error("ROWSIDE_DEMO_API_PORT and ROWSIDE_DEMO_FRONTEND_PORT must differ")
    # Export defaults too so frontend-local .env files cannot change the selected ports.
    env["ROWSIDE_DEMO_API_PORT"] = str(api_port)
    env["ROWSIDE_DEMO_FRONTEND_PORT"] = str(frontend_port)
    processes: list[subprocess.Popen[bytes]] = []
    api_process: subprocess.Popen[bytes] | None = None
    try:
        if server in ("api", "both"):
            api_process = _start_api(api_port, env)
            processes.append(api_process)
            source_state = _python_source_state()
        if server in ("frontend", "both"):
            processes.append(_start_frontend(env))
        if server == "both":
            print(f"Demo: http://127.0.0.1:{frontend_port}/ (Ctrl+C stops both servers)", flush=True)
        while True:
            for process in processes:
                status = process.poll()
                if status is not None:
                    return status if status != 0 else 1
            if api_process is not None:
                current_state = _python_source_state()
                if current_state != source_state:
                    print("Python source changed; restarting the API", flush=True)
                    stop([api_process])
                    api_process = _start_api(api_port, env)
                    processes[0] = api_process
                    source_state = current_state
            time.sleep(0.5)
    except KeyboardInterrupt:
        return SIGINT_EXIT_CODE
    finally:
        stop(processes)


def _start_api(port: int, env: dict[str, str]) -> subprocess.Popen[bytes]:
    """Start Uvicorn with an event loop that can spawn row workers on Windows."""
    return spawn(
        [
            sys.executable,
            "-m",
            "uvicorn",
            "rowside.demo.web.server:app",
            "--host",
            "127.0.0.1",
            "--port",
            str(port),
        ],
        cwd=ROOT,
        env=env,
    )


def _start_frontend(env: dict[str, str]) -> subprocess.Popen[bytes]:
    """Start Vite directly so shutdown does not leave an npm wrapper behind."""
    node = shutil.which("node")
    entry = FRONTEND / "node_modules" / "vite" / "bin" / "vite.js"
    if node is None or not entry.is_file():
        raise RuntimeError("Frontend dependencies are missing. Run 'pixi run -e dev setup-demo'")
    return spawn([node, str(entry)], cwd=FRONTEND, env=env)


def _python_source_state() -> dict[Path, int]:
    """Snapshot Python file mtimes so the launcher can restart the API on edits."""
    return {path: path.stat().st_mtime_ns for path in (ROOT / "src").rglob("*.py")}


if __name__ == "__main__":
    raise SystemExit(main())
