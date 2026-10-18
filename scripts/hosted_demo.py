"""Run the hosted-flow pilot API and Docker supervisor on loopback."""

import os
import secrets
import subprocess
import sys
import time
from pathlib import Path

from dotenv import dotenv_values
from slack_sdk import WebClient
from slack_sdk.errors import SlackApiError

from scripts.process_tools import port_from_env, spawn, stop

ROOT = Path(__file__).resolve().parent.parent
DEFAULT_API_PORT = 8000
DEFAULT_SUPERVISOR_PORT = 8010
_SUPERVISOR_HOST_KEYS = (
    "PATH",
    "SYSTEMROOT",
    "WINDIR",
    "COMSPEC",
    "TEMP",
    "TMP",
    "TMPDIR",
    "USERPROFILE",
    "HOME",
    "CONDA_PREFIX",
    "PYTHONPATH",
)


def main() -> int:
    """Start both pilot services until interrupted or one process exits."""
    env = _environment()
    api_port = port_from_env("ROWSIDE_API_PORT", DEFAULT_API_PORT, env)
    supervisor_port = port_from_env("ROWSIDE_SUPERVISOR_PORT", DEFAULT_SUPERVISOR_PORT, env)
    if api_port == supervisor_port:
        raise ValueError("ROWSIDE_API_PORT and ROWSIDE_SUPERVISOR_PORT must differ")
    env["ROWSIDE_SUPERVISOR_URL"] = f"http://127.0.0.1:{supervisor_port}"
    env["ROWSIDE_PRIVATE_FILE_ROOT"] = str(ROOT / "data" / "hosted-files")
    env["ROWSIDE_OAUTH_DATABASE"] = str(ROOT / "data" / "hosted-oauth.sqlite3")
    env["ROWSIDE_FRONTEND_DIST"] = str(ROOT / "frontend" / "dist")
    Path(env["ROWSIDE_PRIVATE_FILE_ROOT"]).mkdir(mode=0o700, parents=True, exist_ok=True)
    if not Path(env["ROWSIDE_FRONTEND_DIST"], "index.html").is_file():
        raise ValueError("Build the frontend before starting the hosted demo")
    env.setdefault("ROWSIDE_VIEWER_SIGNING_KEY_HEX", secrets.token_hex(32))
    env.setdefault("ROWSIDE_SUPERVISOR_API_TOKEN", secrets.token_urlsafe(32))
    if "ROWSIDE_TEAM_ID" not in env:
        env["ROWSIDE_TEAM_ID"] = _bot_team_id(env["SLACK_BOT_TOKEN"])

    processes: list[subprocess.Popen[bytes]] = []
    try:
        processes.append(
            _start_service(
                "rowside.worker.supervisor.entrypoint:create_app_from_env",
                supervisor_port,
                _supervisor_environment(env),
            )
        )
        processes.append(_start_service("rowside.hosted.entrypoint:create_app_from_env", api_port, env))
        print(f"Hosted pilot API: http://127.0.0.1:{api_port}/", flush=True)
        print(f"Slack HTTPS origin: {env['ROWSIDE_PUBLIC_ORIGIN']}", flush=True)
        print("OAuth and ticket query strings are omitted from local Uvicorn access logs.", flush=True)
        while True:
            for process in processes:
                status = process.poll()
                if status is not None:
                    return status if status != 0 else 1
            time.sleep(0.5)
    except KeyboardInterrupt:
        return 130
    finally:
        stop(processes)


def _environment() -> dict[str, str]:
    """Load local development values without printing credentials."""
    env = os.environ.copy()
    for name, value in dotenv_values(ROOT / ".env").items():
        if isinstance(value, str) and name not in env:
            env[name] = value
    for name in (
        "SLACK_BOT_TOKEN",
        "SLACK_SIGNING_SECRET",
        "SLACK_CLIENT_ID",
        "SLACK_CLIENT_SECRET",
        "ROWSIDE_PUBLIC_ORIGIN",
    ):
        if not env.get(name):
            raise ValueError(f"{name} is required for the hosted Slack demo")
    env["ROWSIDE_PUBLIC_ORIGIN"] = env["ROWSIDE_PUBLIC_ORIGIN"].rstrip("/")
    return env


def _bot_team_id(bot_token: str) -> str:
    """Use the configured bot's workspace for the single-workspace pilot."""
    try:
        team_id = WebClient(token=bot_token).auth_test().get("team_id")
    except SlackApiError as error:
        raise RuntimeError("Could not identify the Slack bot workspace") from error
    if not isinstance(team_id, str) or not team_id.startswith("T"):
        raise RuntimeError("Slack did not return a workspace ID for the bot")
    return team_id


def _supervisor_environment(env: dict[str, str]) -> dict[str, str]:
    """Pass Docker process basics without Slack or viewer credentials."""
    supervisor_env = {name: env[name] for name in _SUPERVISOR_HOST_KEYS if name in env}
    supervisor_env["ROWSIDE_SUPERVISOR_API_TOKEN"] = env["ROWSIDE_SUPERVISOR_API_TOKEN"]
    supervisor_env["ROWSIDE_PRIVATE_FILE_ROOT"] = env["ROWSIDE_PRIVATE_FILE_ROOT"]
    if "ROWSIDE_WORKER_IMAGE" in env:
        supervisor_env["ROWSIDE_WORKER_IMAGE"] = env["ROWSIDE_WORKER_IMAGE"]
    for name in (
        "ROWSIDE_MAX_EXPORT_MIB",
        "ROWSIDE_WORKER_MEMORY_MIB",
        "ROWSIDE_WORKER_SCRATCH_MIB",
        "ROWSIDE_DUCKDB_MEMORY_MIB",
        "ROWSIDE_EXPORT_TIMEOUT_SECONDS",
    ):
        if name in env:
            supervisor_env[name] = env[name]
    return supervisor_env


def _start_service(factory: str, port: int, env: dict[str, str]) -> subprocess.Popen[bytes]:
    """Start one Uvicorn service without logging OAuth codes or launch tickets."""
    return spawn(
        [
            sys.executable,
            "-m",
            "uvicorn",
            factory,
            "--factory",
            "--host",
            "127.0.0.1",
            "--port",
            str(port),
            "--no-access-log",
        ],
        cwd=ROOT,
        env=env,
    )


if __name__ == "__main__":
    raise SystemExit(main())
