"""Manage the isolated, synthetic PostgreSQL development database."""

import argparse
import json
import os
import secrets
import subprocess
import sys
import tempfile
from pathlib import Path

from dotenv import dotenv_values

from rowside.domain.db_resource import DatabaseResourceRegistry
from rowside.domain.worker_limits import MIB

ROOT = Path(__file__).resolve().parents[2]
SECRETS_PATH = ROOT / ".tools" / "pg-demo.env"
READER_SECRET_PATH = ROOT / ".tools" / "pg-demo-reader.secret"
RESOURCES_PATH = ROOT / ".tools" / "db-resources.local.json"
COMPOSE_PATH = ROOT / "compose.yaml"
PROJECT_NAME = "rowside-pg-demo"
NETWORK_NAME = "rowside-pg-demo_database"
MAX_DEMO_DB_MEMORY_MIB = 768
_ADMIN_PASSWORD = "ROWSIDE_PG_ADMIN_PASSWORD"
_READER_PASSWORD = "ROWSIDE_PG_READER_PASSWORD"


def main() -> int:
    """Configure or inspect the PostgreSQL fixture launched by root Compose."""
    parser = argparse.ArgumentParser(
        prog="pixi run -e dev python -m sql.demo.manage", description="Manage the synthetic Rowside PostgreSQL fixture"
    )
    parser.add_argument("action", choices=("check", "probe", "configure"))
    parser.add_argument("--team-id", help="Workspace granted access to the synthetic database")
    parser.add_argument("--user-id", help="Slack user granted access to the synthetic database")
    args = parser.parse_args()
    if args.action == "configure" and (not args.team_id or not args.user_id):
        parser.error("Configure requires --team-id and --user-id")

    try:
        if args.action == "check":
            _verify_reader(_check_passwords())
        elif args.action == "probe":
            _probe_network()
        else:
            _configure_resource(args.team_id, args.user_id)
    except (OSError, ValueError, subprocess.CalledProcessError) as error:
        print(f"PostgreSQL demo setup failed: {error}", file=sys.stderr)
        return 1
    return 0


def _check_passwords() -> dict[str, str]:
    """Read the password file written by the root Compose setup service."""
    if READER_SECRET_PATH.is_symlink() or not READER_SECRET_PATH.is_file():
        raise ValueError("Run 'docker compose up -d --wait' before checking PostgreSQL")
    password = READER_SECRET_PATH.read_text(encoding="utf-8").strip()
    if len(password) < 16:
        raise ValueError("The ignored PostgreSQL reader password file is incomplete")
    return {_READER_PASSWORD: password}


def _load_passwords(*, create: bool) -> dict[str, str]:
    """Read the ignored local secret file, creating it only for a start/reset."""
    if SECRETS_PATH.is_symlink():
        raise ValueError("The PostgreSQL demo secret path must not be a symbolic link")
    if not SECRETS_PATH.is_file():
        if not create:
            raise ValueError("Start the root Compose stack first to create the ignored local passwords")
        SECRETS_PATH.parent.mkdir(parents=True, exist_ok=True)
        descriptor = os.open(SECRETS_PATH, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600)
        with os.fdopen(descriptor, "w", encoding="utf-8") as stream:
            stream.write(f"{_ADMIN_PASSWORD}={secrets.token_urlsafe(36)}\n")
            stream.write(f"{_READER_PASSWORD}={secrets.token_urlsafe(36)}\n")
    values = dotenv_values(SECRETS_PATH, interpolate=False)
    passwords = {name: values.get(name) for name in (_ADMIN_PASSWORD, _READER_PASSWORD)}
    if any(not isinstance(value, str) or len(value) < 32 for value in passwords.values()):
        raise ValueError("The ignored PostgreSQL demo password file is incomplete")
    return {name: str(value) for name, value in passwords.items()}


def _compose(passwords: dict[str, str], *args: str) -> subprocess.CompletedProcess[bytes]:
    """Run Compose against exactly the dedicated demo project and file."""
    environment = os.environ.copy()
    if _ADMIN_PASSWORD in passwords:
        environment[_ADMIN_PASSWORD] = passwords[_ADMIN_PASSWORD]
    command = [
        "docker",
        "compose",
        "--project-name",
        PROJECT_NAME,
        "--file",
        str(COMPOSE_PATH),
        *args,
    ]
    return subprocess.run(command, cwd=ROOT, env=environment, check=True, capture_output=True)


def _start(passwords: dict[str, str]) -> None:
    """Bring up the database, set the reader secret, and check its grants."""
    _compose(passwords, "config", "--quiet")
    print("Starting the isolated PostgreSQL demo project...")
    _compose(passwords, "up", "--detach", "--wait")
    statements = (
        f"ALTER ROLE postgres PASSWORD {_sql_literal(passwords[_ADMIN_PASSWORD])};\n"
        f"ALTER ROLE rowside_reader PASSWORD {_sql_literal(passwords[_READER_PASSWORD])};\n"
        "REVOKE CONNECT ON DATABASE postgres, template1 FROM PUBLIC;\n"
    )
    result = _compose_with_input(
        passwords,
        statements.encode("utf-8"),
        "exec",
        "--no-TTY",
        "db",
        "psql",
        "--no-psqlrc",
        "--set=ON_ERROR_STOP=1",
        "--username=postgres",
        "--dbname=rowside_demo",
    )
    if result.returncode:
        raise ValueError("Could not apply demo database credentials")
    _write_private_file(READER_SECRET_PATH, passwords[_READER_PASSWORD] + "\n")
    _verify_reader(passwords)
    _probe_network()


def _verify_reader(passwords: dict[str, str]) -> None:
    """Check fixture counts and negative privileges over password-authenticated TCP."""
    _verify_container_limits(passwords)
    for table, count in (("customers", "30"), ("orders", "400"), ("order_items", "800")):
        result = _reader_query(passwords, f"SELECT count(*) FROM demo.{table};")
        if result.returncode or result.stdout.decode("utf-8").strip() != count:
            raise ValueError("The demo reader could not query the expected synthetic rows")
    for catalog_query in (
        "SELECT count(*) FROM pg_extension WHERE extname <> 'plpgsql';",
        "SELECT count(*) FROM pg_proc AS p JOIN pg_namespace AS n ON n.oid = p.pronamespace "
        "WHERE n.nspname NOT IN ('pg_catalog', 'information_schema');",
    ):
        result = _reader_query(passwords, catalog_query)
        if result.returncode or result.stdout.decode("utf-8").strip() != "0":
            raise ValueError("The synthetic database has unexpected callable functions or extensions")
    for database in ("postgres", "template1"):
        result = _reader_query(passwords, "SELECT current_database();", database=database)
        if result.returncode == 0 or b"permission denied for database" not in result.stderr.lower():
            raise ValueError("The demo reader can reach a database outside rowside_demo")
    for statement in (
        "INSERT INTO demo.customers VALUES (999, 'Denied', 'Denied');",
        "CREATE TABLE demo.denied (value integer);",
        "SELECT * FROM pg_authid;",
    ):
        result = _reader_query(passwords, statement)
        if result.returncode == 0 or b"permission denied" not in result.stderr.lower():
            raise ValueError("The demo reader has broader privileges than intended")
    print("Demo PostgreSQL ready: 30 customers, 400 orders, 800 line items; reader writes denied.")


def _verify_container_limits(passwords: dict[str, str]) -> None:
    """Require the running demo database to have its Compose memory boundary."""
    container_id = _compose(passwords, "ps", "-q", "db").stdout.decode("utf-8").strip()
    if not container_id:
        raise ValueError("The demo PostgreSQL container is not running")
    inspection = subprocess.run(["docker", "inspect", container_id], capture_output=True, check=True)
    try:
        details = json.loads(inspection.stdout)[0]["HostConfig"]
    except (ValueError, IndexError, KeyError, TypeError) as error:
        raise ValueError("Could not inspect the demo PostgreSQL container limits") from error
    memory = details.get("Memory")
    if (
        not isinstance(memory, int)
        or memory <= 0
        or memory > MAX_DEMO_DB_MEMORY_MIB * MIB
        or details.get("MemorySwap") != memory
    ):
        raise ValueError("The demo PostgreSQL memory cap is inactive; run 'docker compose up -d --wait' to apply it")


def _reader_query(
    passwords: dict[str, str], sql: str, *, database: str = "rowside_demo"
) -> subprocess.CompletedProcess[bytes]:
    """Send the reader password through stdin, never the Docker command line."""
    if database not in {"rowside_demo", "postgres", "template1"}:
        raise ValueError("Unsupported demo database probe")
    payload = (passwords[_READER_PASSWORD] + "\n" + sql + "\n").encode("utf-8")
    script = (
        "IFS= read -r PGPASSWORD; export PGPASSWORD; "
        "exec psql --no-psqlrc --set=ON_ERROR_STOP=1 --tuples-only --no-align "
        f"--host=127.0.0.1 --username=rowside_reader --dbname={database}"
    )
    return _compose_with_input(passwords, payload, "exec", "--no-TTY", "db", "sh", "-c", script)


def _probe_network() -> None:
    """Verify the actual Compose network denies routes outside PostgreSQL."""
    inspection = subprocess.run(["docker", "network", "inspect", NETWORK_NAME], capture_output=True, check=True)
    networks = json.loads(inspection.stdout)
    if len(networks) != 1 or not networks[0]["Internal"] or networks[0]["EnableIPv6"]:
        raise ValueError("The PostgreSQL demo network lacks the required isolation")
    if networks[0].get("Options", {}).get("com.docker.network.bridge.gateway_mode_ipv4") != "isolated":
        raise ValueError("The PostgreSQL demo network has a host-accessible bridge gateway")
    probe = """
set -eu
getent hosts db >/dev/null || { echo 'PostgreSQL service DNS failed'; exit 10; }
pg_isready -h db -p 5432 -U rowside_reader -d rowside_demo >/dev/null || {
  echo 'PostgreSQL service is unreachable'; exit 11;
}
if getent hosts example.com >/dev/null; then echo 'External DNS is reachable'; exit 12; fi
if awk 'NR > 1 && $2 == "00000000" { found = 1 } END { exit !found }' /proc/net/route; then
  echo 'A default IPv4 route exists'; exit 13
fi
if timeout 2 bash -c 'echo > /dev/tcp/1.1.1.1/443' 2>/dev/null; then
  echo 'Public internet is reachable'; exit 14
fi
if timeout 2 bash -c 'echo > /dev/tcp/host.docker.internal/8000' 2>/dev/null; then
  echo 'Docker host service is reachable'; exit 15
fi
"""
    result = subprocess.run(
        ["docker", "run", "--rm", "--network", NETWORK_NAME, "--entrypoint", "bash", "postgres:18.6", "-c", probe],
        capture_output=True,
    )
    if result.returncode:
        raise ValueError(result.stdout.decode("utf-8").strip() or "Network isolation probe failed")
    print("PostgreSQL network probe passed: DB reachable; host and external routes blocked.")


def _configure_resource(team_id: str, user_id: str) -> None:
    """Write one explicit local Slack grant without storing a password."""
    if not READER_SECRET_PATH.is_file():
        raise ValueError("Run 'docker compose up -d --wait' before configuring the PostgreSQL resource")
    if RESOURCES_PATH.exists() or RESOURCES_PATH.is_symlink():
        raise ValueError("Local database resource config already exists; edit it explicitly")
    config: dict[str, object] = {
        "resources": [
            {
                "id": "demo-analytics",
                "label": "Demo Analytics",
                "kind": "postgres",
                "team_id": team_id,
                "allowed_user_ids": [user_id],
                "host": "db",
                "port": 5432,
                "database": "rowside_demo",
                "username": "rowside_reader",
                "password_file": ".tools/pg-demo-reader.secret",
                "docker_network": NETWORK_NAME,
                "transport": "isolated_local",
            }
        ]
    }
    DatabaseResourceRegistry.model_validate(config)
    _write_private_file(RESOURCES_PATH, json.dumps(config, indent=2) + "\n")
    print(f"Configured Demo Analytics for {team_id}/{user_id}; no database password is in the registry.")


def _write_private_file(path: Path, content: str) -> None:
    """Create or atomically replace an ignored local secret or config file."""
    if path.is_symlink():
        raise ValueError("A PostgreSQL demo private path must not be a symbolic link")
    if path.is_file() and path.read_text(encoding="utf-8") == content:
        return
    path.parent.mkdir(parents=True, exist_ok=True)
    descriptor, temporary = tempfile.mkstemp(prefix=f".{path.name}-", dir=path.parent)
    try:
        with os.fdopen(descriptor, "w", encoding="utf-8") as stream:
            stream.write(content)
        os.replace(temporary, path)
    finally:
        Path(temporary).unlink(missing_ok=True)


def _compose_with_input(passwords: dict[str, str], payload: bytes, *args: str) -> subprocess.CompletedProcess[bytes]:
    """Pass private SQL or a password through stdin without exposing output."""
    environment = os.environ.copy()
    if _ADMIN_PASSWORD in passwords:
        environment[_ADMIN_PASSWORD] = passwords[_ADMIN_PASSWORD]
    command = ["docker", "compose", "--project-name", PROJECT_NAME, "--file", str(COMPOSE_PATH), *args]
    return subprocess.run(command, cwd=ROOT, env=environment, input=payload, capture_output=True)


def _sql_literal(value: str) -> str:
    """Quote a generated password for the private bootstrap SQL."""
    return "'" + value.replace("'", "''") + "'"


if __name__ == "__main__":
    raise SystemExit(main())
