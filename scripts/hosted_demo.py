"""Loopback launcher for the hosted Slack pilot API and private worker supervisor.

Starts both Uvicorn services with access logging disabled (keeping OAuth codes
and launch tickets out of logs), passes a stripped environment without Slack or
viewer credentials to the supervisor, and stops both process groups together on
exit.
"""

import argparse
import json
import secrets
import subprocess
import sys
import time
from pathlib import Path

from slack_sdk import WebClient
from slack_sdk.errors import SlackApiError

from rowside.domain.export import DEFAULT_PENDING_EXPORT_MIB
from rowside.domain.worker_limits import WORKER_LIMIT_ENV_KEYS, worker_limits_from_env
from rowside.runtime_environment import load_environment, runtime_path
from rowside.settings import (
    DEFAULT_FRONTEND_DIST,
    DEFAULT_OAUTH_DATABASE,
    DEFAULT_POST_RECORD_DIRECTORY,
    DEFAULT_PRIVATE_FILE_ROOT,
    DEFAULT_STATE_DIRECTORY,
)
from rowside.slack.embed_policy import validate_viewer_origin
from rowside.worker.container.runtime import (
    DEFAULT_PG_WORKER_IMAGE,
    DEFAULT_STARROCKS_WORKER_IMAGE,
    DEFAULT_WORKER_IMAGE,
)
from scripts.process_tools import SIGINT_EXIT_CODE, port_from_env, spawn, stop

ROOT = Path(__file__).resolve().parent.parent
DEFAULT_API_PORT = 8000
DEFAULT_SUPERVISOR_PORT = 8010
_REQUIRED_KEYS = (
    "SLACK_BOT_TOKEN",
    "SLACK_SIGNING_SECRET",
    "SLACK_CLIENT_ID",
    "SLACK_CLIENT_SECRET",
    "ROWSIDE_PUBLIC_ORIGIN",
)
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
    """Run the hosted pilot API and worker supervisor until interrupted or either exits.

    Supports `--env-file` for an isolated profile and `--dry-run` to print a
    credential-free JSON summary and return `0`. Live runs require a built
    frontend (`ROWSIDE_FRONTEND_DIST/index.html`), create runtime directories
    (`0o700`), and generate ephemeral signing/supervisor tokens when unset.
    Discovers the workspace via `auth.test` (checking `ROWSIDE_TEAM_ID` if
    set), then starts both Uvicorn processes on `127.0.0.1`.

    Returns `130` on `KeyboardInterrupt` or the exiting child's nonzero status
    (mapping exit `0` to `1`), stopping both process groups in `finally`.
    Raises `ValueError` for invalid or missing settings or an unbuilt frontend,
    and `RuntimeError` if Slack workspace discovery fails.
    """
    parser = argparse.ArgumentParser(description="Run the hosted Rowside pilot")
    parser.add_argument("--env-file", type=Path, help="Use only this profile's Slack and Rowside values")
    parser.add_argument(
        "--dry-run", action="store_true", help="Show paths and missing settings without starting services"
    )
    args = parser.parse_args()
    env = _environment(args.env_file, require_credentials=not args.dry_run)
    api_port = port_from_env("ROWSIDE_API_PORT", DEFAULT_API_PORT, env)
    supervisor_port = port_from_env("ROWSIDE_SUPERVISOR_PORT", DEFAULT_SUPERVISOR_PORT, env)
    if args.dry_run:
        print(json.dumps(_environment_summary(env, args.env_file), indent=2))
        return 0
    if not Path(env["ROWSIDE_FRONTEND_DIST"], "index.html").is_file():
        raise ValueError("Build the frontend before starting the hosted demo")
    for name in ("ROWSIDE_PRIVATE_FILE_ROOT", "ROWSIDE_STATE_DIRECTORY"):
        Path(env[name]).mkdir(mode=0o700, parents=True, exist_ok=True)
    Path(env["ROWSIDE_OAUTH_DATABASE"]).parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    env["ROWSIDE_VIEWER_SIGNING_KEY_HEX"] = env.get("ROWSIDE_VIEWER_SIGNING_KEY_HEX") or secrets.token_hex(32)
    env["ROWSIDE_SUPERVISOR_API_TOKEN"] = env.get("ROWSIDE_SUPERVISOR_API_TOKEN") or secrets.token_urlsafe(32)
    team_id = _bot_team_id(env["SLACK_BOT_TOKEN"])
    if env.get("ROWSIDE_TEAM_ID", team_id) != team_id:
        raise ValueError("The bot token belongs to another workspace than ROWSIDE_TEAM_ID")
    env["ROWSIDE_TEAM_ID"] = team_id

    processes: list[subprocess.Popen[bytes]] = []
    try:
        print(f"[API] Starting hosted API: http://127.0.0.1:{api_port}/ (Slack, OAuth, viewer)", flush=True)
        print(
            f"[Supervisor] Starting private worker supervisor: http://127.0.0.1:{supervisor_port}/ "
            "(Docker query workers)",
            flush=True,
        )
        print(f"[API] Slack HTTPS origin: {env['ROWSIDE_PUBLIC_ORIGIN']}", flush=True)
        print("OAuth and ticket query strings are omitted from local Uvicorn access logs.", flush=True)
        processes.append(
            _start_service(
                "rowside.worker.supervisor.entrypoint:create_app_from_env",
                supervisor_port,
                _supervisor_environment(env),
            )
        )
        processes.append(_start_service("rowside.hosted.entrypoint:create_app_from_env", api_port, env))
        while True:
            for process in processes:
                status = process.poll()
                if status is not None:
                    return status if status != 0 else 1
            time.sleep(0.5)
    except KeyboardInterrupt:
        return SIGINT_EXIT_CODE
    finally:
        stop(processes)


def _environment(env_file: Path | None = None, *, require_credentials: bool = True) -> dict[str, str]:
    """Load local development values without printing credentials."""
    env = load_environment(ROOT, env_file)
    for name in _REQUIRED_KEYS:
        if require_credentials and not env.get(name):
            raise ValueError(f"{name} is required for the hosted Slack demo")
    if env.get("ROWSIDE_PUBLIC_ORIGIN"):
        env["ROWSIDE_PUBLIC_ORIGIN"] = validate_viewer_origin(env["ROWSIDE_PUBLIC_ORIGIN"].rstrip("/"))
    api_port = port_from_env("ROWSIDE_API_PORT", DEFAULT_API_PORT, env)
    supervisor_port = port_from_env("ROWSIDE_SUPERVISOR_PORT", DEFAULT_SUPERVISOR_PORT, env)
    if api_port == supervisor_port:
        raise ValueError("ROWSIDE_API_PORT and ROWSIDE_SUPERVISOR_PORT must differ")
    env["ROWSIDE_SUPERVISOR_URL"] = f"http://127.0.0.1:{supervisor_port}"
    for name, default in (
        ("ROWSIDE_PRIVATE_FILE_ROOT", DEFAULT_PRIVATE_FILE_ROOT),
        ("ROWSIDE_OAUTH_DATABASE", DEFAULT_OAUTH_DATABASE),
        ("ROWSIDE_STATE_DIRECTORY", DEFAULT_STATE_DIRECTORY),
        ("ROWSIDE_FRONTEND_DIST", DEFAULT_FRONTEND_DIST),
        ("ROWSIDE_POST_RECORD_DIRECTORY", DEFAULT_POST_RECORD_DIRECTORY),
    ):
        env[name] = str(runtime_path(ROOT, env, name, default))
    local_resources = ROOT / ".tools" / "db-resources.local.json"
    if env_file is None and not env.get("ROWSIDE_DB_RESOURCES_FILE") and local_resources.is_file():
        env["ROWSIDE_DB_RESOURCES_FILE"] = str(local_resources)
    if env.get("ROWSIDE_DB_RESOURCES_FILE"):
        env["ROWSIDE_DB_RESOURCES_FILE"] = str(
            runtime_path(ROOT, env, "ROWSIDE_DB_RESOURCES_FILE", ".tools/db-resources.local.json")
        )
    limits = worker_limits_from_env(env)
    if int(env.get("ROWSIDE_PENDING_EXPORT_MIB", str(DEFAULT_PENDING_EXPORT_MIB))) < limits.max_export_mib:
        raise ValueError("Pending export memory must cover one configured export")
    return env


def _environment_summary(env: dict[str, str], env_file: Path | None) -> dict[str, object]:
    """Describe the selected profile without returning credential values."""
    return {
        "profile": str((ROOT / env_file.expanduser()).resolve())
        if env_file is not None
        else "process environment and .env",
        "public_origin": env.get("ROWSIDE_PUBLIC_ORIGIN") or None,
        "api_port": port_from_env("ROWSIDE_API_PORT", DEFAULT_API_PORT, env),
        "supervisor_url": env["ROWSIDE_SUPERVISOR_URL"],
        "oauth_database": env["ROWSIDE_OAUTH_DATABASE"],
        "state_directory": env["ROWSIDE_STATE_DIRECTORY"],
        "private_file_root": env["ROWSIDE_PRIVATE_FILE_ROOT"],
        "frontend_dist": env["ROWSIDE_FRONTEND_DIST"],
        "post_record_directory": env["ROWSIDE_POST_RECORD_DIRECTORY"],
        "worker_image": env.get("ROWSIDE_WORKER_IMAGE", DEFAULT_WORKER_IMAGE),
        "pg_worker_image": env.get("ROWSIDE_PG_WORKER_IMAGE", DEFAULT_PG_WORKER_IMAGE),
        "starrocks_worker_image": env.get("ROWSIDE_STARROCKS_WORKER_IMAGE", DEFAULT_STARROCKS_WORKER_IMAGE),
        "db_resources_file": env.get("ROWSIDE_DB_RESOURCES_FILE"),
        "missing_values": [name for name in _REQUIRED_KEYS if not env.get(name)],
    }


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
    for name in ("ROWSIDE_WORKER_IMAGE", "ROWSIDE_PG_WORKER_IMAGE", "ROWSIDE_STARROCKS_WORKER_IMAGE"):
        if name in env:
            supervisor_env[name] = env[name]
    if env.get("ROWSIDE_DB_RESOURCES_FILE"):
        supervisor_env["ROWSIDE_DB_RESOURCES_FILE"] = env["ROWSIDE_DB_RESOURCES_FILE"]
    for name in WORKER_LIMIT_ENV_KEYS:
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
