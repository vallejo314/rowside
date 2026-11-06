"""Manage the synthetic StarRocks container and its local read grant."""

import argparse
import json
import os
import secrets
import subprocess
import sys
import tempfile
from pathlib import Path

from rowside.data.starrocks_connection import is_starrocks_fingerprint
from rowside.domain.db_resource import STARROCKS_DEMO_NETWORK, DatabaseResourceRegistry

from .bootstrap import prepare_database
from .reader_password import validate_reader_password

ROOT = Path(__file__).resolve().parents[2]
COMPOSE_PATH = Path(__file__).resolve().parent / "compose.yaml"
READER_SECRET_PATH = ROOT / ".tools" / "starrocks-demo-reader.secret"
RESOURCES_PATH = ROOT / ".tools" / "db-resources.local.json"
PROJECT_NAME = "rowside-starrocks-demo"


def main() -> int:
    """Configure the StarRocks resource after root Compose startup."""
    parser = argparse.ArgumentParser(prog="pixi run -e dev python -m sql.starrocks_demo.manage")
    parser.add_argument("action", choices=("configure",))
    parser.add_argument("--team-id")
    parser.add_argument("--user-id")
    args = parser.parse_args()
    if args.action == "configure" and (not args.team_id or not args.user_id):
        parser.error("Configure requires --team-id and --user-id")
    try:
        _configure(args.team_id, args.user_id)
    except (OSError, ValueError, subprocess.CalledProcessError) as error:
        print(f"StarRocks demo setup failed: {error}", file=sys.stderr)
        return 1
    return 0


def _compose(*args: str) -> subprocess.CompletedProcess[bytes]:
    return subprocess.run(
        ["docker", "compose", "--project-name", PROJECT_NAME, "--file", str(COMPOSE_PATH), *args],
        cwd=ROOT,
        check=True,
        capture_output=True,
    )


def _start() -> None:
    secret = _reader_password(create=True)
    _compose("config", "--quiet")
    print("Starting the isolated StarRocks demo project...")
    _compose("up", "--detach", "--wait", "--wait-timeout", "240")
    prepare_database(_admin_query, secret)
    _check()


def _check() -> None:
    _check_network()
    secret = _reader_password(create=False)
    fingerprint = _reader_query(secret, "SELECT @@version_comment;")
    current = _reader_query(secret, "SELECT current_version();")
    if (
        fingerprint.returncode
        or current.returncode
        or not is_starrocks_fingerprint(
            fingerprint.stdout.decode("utf-8").strip(), current.stdout.decode("utf-8").strip()
        )
    ):
        raise ValueError("The reader endpoint is not StarRocks")
    count = _reader_query(secret, "SELECT count(*) FROM rowside_demo.orders;")
    if count.returncode or count.stdout.decode("utf-8").strip() != "240":
        raise ValueError("The reader cannot see 240 synthetic orders")
    denied = _reader_query(secret, "CREATE TABLE IF NOT EXISTS rowside_demo.orders LIKE rowside_demo.orders;")
    if denied.returncode == 0 or b"access denied" not in denied.stderr.lower():
        raise ValueError("The demo reader has write privileges")
    hidden = _reader_query(secret, "SELECT * FROM rowside_demo.private_orders;")
    if hidden.returncode == 0 or b"access denied" not in hidden.stderr.lower():
        raise ValueError("The demo reader can read an ungranted table")
    print("StarRocks demo ready: 240 synthetic orders; reader writes denied.")


def _check_network() -> None:
    result = subprocess.run(["docker", "network", "inspect", STARROCKS_DEMO_NETWORK], capture_output=True, check=True)
    networks = json.loads(result.stdout)
    if len(networks) != 1 or not networks[0]["Internal"] or networks[0]["EnableIPv6"]:
        raise ValueError("The StarRocks demo network lacks the required isolation")
    if networks[0].get("Options", {}).get("com.docker.network.bridge.gateway_mode_ipv4") != "isolated":
        raise ValueError("The StarRocks demo network has a host-accessible gateway")


def _admin_query(sql: str) -> subprocess.CompletedProcess[bytes]:
    return subprocess.run(
        [
            "docker",
            "compose",
            "--project-name",
            PROJECT_NAME,
            "--file",
            str(COMPOSE_PATH),
            "exec",
            "--no-TTY",
            "starrocks",
            "mysql",
            "-h",
            "127.0.0.1",
            "-P",
            "9030",
            "-u",
            "root",
            "-N",
            "-B",
            "-s",
        ],
        cwd=ROOT,
        input=sql.encode("utf-8"),
        capture_output=True,
    )


def _reader_query(password: str, sql: str) -> subprocess.CompletedProcess[bytes]:
    script = (
        "IFS= read -r MYSQL_PWD; export MYSQL_PWD; "
        "exec mysql -h 127.0.0.1 -P 9030 -u rowside_reader -D rowside_demo -N -B -s"
    )
    return subprocess.run(
        [
            "docker",
            "compose",
            "--project-name",
            PROJECT_NAME,
            "--file",
            str(COMPOSE_PATH),
            "exec",
            "--no-TTY",
            "starrocks",
            "sh",
            "-c",
            script,
        ],
        cwd=ROOT,
        input=(password + "\n" + sql + "\n").encode("utf-8"),
        capture_output=True,
    )


def _reader_password(*, create: bool) -> str:
    if READER_SECRET_PATH.is_symlink():
        raise ValueError("The StarRocks demo secret path must not be a symbolic link")
    if not READER_SECRET_PATH.is_file():
        if not create:
            raise ValueError("Start the root Compose stack first to create the ignored reader password")
        READER_SECRET_PATH.parent.mkdir(parents=True, exist_ok=True)
        descriptor = os.open(READER_SECRET_PATH, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600)
        with os.fdopen(descriptor, "w", encoding="utf-8") as stream:
            stream.write(secrets.token_urlsafe(36) + "\n")
    secret = READER_SECRET_PATH.read_text(encoding="utf-8").strip()
    validate_reader_password(secret)
    return secret


def _configure(team_id: str, user_id: str) -> None:
    _reader_password(create=False)
    if RESOURCES_PATH.is_symlink():
        raise ValueError("The local database registry path must not be a symbolic link")
    if RESOURCES_PATH.is_file():
        data = json.loads(RESOURCES_PATH.read_text(encoding="utf-8"))
    else:
        data = {"resources": []}
    resources = data.get("resources")
    if not isinstance(resources, list):
        raise ValueError("The local database registry is invalid")
    if any(isinstance(item, dict) and item.get("team_id") != team_id for item in resources):
        raise ValueError("The existing database resources belong to another workspace")
    if any(isinstance(item, dict) and item.get("id") == "starrocks-demo" for item in resources):
        raise ValueError("The StarRocks demo resource already exists; edit its grant explicitly")
    resources.append(
        {
            "id": "starrocks-demo",
            "label": "StarRocks Demo",
            "kind": "starrocks",
            "team_id": team_id,
            "allowed_user_ids": [user_id],
            "host": "starrocks",
            "port": 9030,
            "database": "rowside_demo",
            "username": "rowside_reader",
            "password_file": ".tools/starrocks-demo-reader.secret",
            "docker_network": STARROCKS_DEMO_NETWORK,
            "transport": "starrocks_demo",
        }
    )
    DatabaseResourceRegistry.model_validate(data)
    RESOURCES_PATH.parent.mkdir(parents=True, exist_ok=True)
    descriptor, temporary = tempfile.mkstemp(prefix=".db-resources-", dir=RESOURCES_PATH.parent)
    try:
        with os.fdopen(descriptor, "w", encoding="utf-8") as stream:
            stream.write(json.dumps(data, indent=2) + "\n")
        os.replace(temporary, RESOURCES_PATH)
    finally:
        Path(temporary).unlink(missing_ok=True)
    print(f"Configured StarRocks Demo for {team_id}/{user_id}; no password is in the registry.")


if __name__ == "__main__":
    raise SystemExit(main())
