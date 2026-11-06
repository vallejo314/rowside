"""Manage the synthetic StarRocks container and its local read grant."""

import argparse
import json
import os
import secrets
import subprocess
import sys
import tempfile
from pathlib import Path
from time import monotonic, sleep

from rowside.data.starrocks_connection import is_starrocks_fingerprint
from rowside.domain.db_resource import STARROCKS_DEMO_NETWORK, DatabaseResourceRegistry

ROOT = Path(__file__).resolve().parents[2]
COMPOSE_PATH = Path(__file__).resolve().parent / "compose.yaml"
READER_SECRET_PATH = ROOT / ".tools" / "starrocks-demo-reader.secret"
RESOURCES_PATH = ROOT / ".tools" / "db-resources.local.json"
PROJECT_NAME = "rowside-starrocks-demo"
PRIORITY_UPGRADE_TABLE = "rowside_demo.orders_priority_upgrade"
ORDER_COLUMNS = (
    ("region", "VARCHAR(20) DEFAULT 'North'"),
    ("sales_channel", "VARCHAR(20) DEFAULT 'Online'"),
    ("quantity", "INT DEFAULT '1'"),
    ("shipping_cost", "DECIMAL(12,2) DEFAULT '0.00'"),
    ("priority", "BOOLEAN DEFAULT 'false'"),
)
ORDER_INSERT_COLUMNS = (
    "order_id",
    "customer_name",
    "status",
    "amount",
    "placed_at",
    "big_value",
    "payload",
    *(name for name, _ in ORDER_COLUMNS),
)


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
    _bootstrap(secret)
    _check()


def _bootstrap(secret: str) -> None:
    statements = [
        ("database", "CREATE DATABASE IF NOT EXISTS rowside_demo;"),
        (
            "table",
            _orders_table_sql("rowside_demo.orders", if_not_exists=True),
        ),
        (
            "private table",
            "CREATE TABLE IF NOT EXISTS rowside_demo.private_orders (order_id BIGINT) "
            "DUPLICATE KEY(order_id) DISTRIBUTED BY HASH(order_id) BUCKETS 1 "
            'PROPERTIES ("replication_num" = "1");',
        ),
        ("reader user", f"CREATE USER IF NOT EXISTS 'rowside_reader'@'%' IDENTIFIED BY {_sql_literal(secret)};"),
        ("reader password", f"ALTER USER 'rowside_reader'@'%' IDENTIFIED BY {_sql_literal(secret)};"),
    ]
    for stage, statement in statements:
        deadline = monotonic() + 180 if stage == "table" else monotonic()
        while True:
            result = _admin_query(statement)
            if result.returncode == 0:
                break
            backend_starting = any(
                marker in result.stderr.lower()
                for marker in (b"no available capacity", b"without enough disk space", b"alive backend is []")
            )
            if stage != "table" or not backend_starting or monotonic() >= deadline:
                if stage == "table":
                    print(result.stderr.decode("utf-8", errors="replace"), file=sys.stderr)
                raise ValueError(f"Could not initialize StarRocks {stage}")
            sleep(3)
    _ensure_orders_columns()
    if _admin_query("GRANT SELECT ON TABLE rowside_demo.orders TO USER 'rowside_reader'@'%';").returncode:
        raise ValueError("Could not grant the StarRocks reader access to orders")
    count = _admin_query("SELECT count(*) FROM rowside_demo.orders;")
    if count.returncode:
        raise ValueError("Could not inspect the synthetic StarRocks table")
    if count.stdout.decode("utf-8").strip() == "0":
        values = []
        for index in range(1, 241):
            status = ("new", "processing", "shipped", "cancelled")[index % 4]
            name = "Café Client" if index == 7 else f"Client {index % 30:02d}"
            amount = f"{index * 3}.{index % 100:02d}"
            large = str((1 << 100) + index) if index == 7 else str(index)
            payload = json.dumps({"order": index, "priority": index % 3}, separators=(",", ":"))
            region = ("North", "South", "East", "West")[index % 4]
            channel = ("Online", "Retail", "Partner")[index % 3]
            priority = "true" if index % 3 == 0 else "false"
            values.append(
                f"({index}, {_sql_literal(name)}, {_sql_literal(status)}, {amount}, "
                f"'2026-10-{(index % 28) + 1:02d} 12:30:00', {large}, "
                f"parse_json({_sql_literal(payload)}), {_sql_literal(region)}, {_sql_literal(channel)}, "
                f"{1 + index % 5}, {index * 23 % 1500 / 100:.2f}, {priority})"
            )
        insert = (
            "INSERT INTO rowside_demo.orders ("
            + ", ".join(ORDER_INSERT_COLUMNS)
            + ") VALUES "
            + ",\n".join(values)
            + ";"
        )
        if _admin_query(insert).returncode:
            raise ValueError("Could not load synthetic StarRocks rows")


def _ensure_orders_columns() -> None:
    result = _admin_query("SHOW COLUMNS FROM rowside_demo.orders;")
    if result.returncode:
        raise ValueError("Could not inspect the StarRocks orders columns")
    existing = _column_types(result.stdout)
    missing = [(name, definition) for name, definition in ORDER_COLUMNS if name not in existing]
    if missing:
        additions = ", ".join(f"{name} {definition}" for name, definition in missing)
        if _admin_query(f"ALTER TABLE rowside_demo.orders ADD COLUMN ({additions});").returncode:
            raise ValueError("Could not widen the StarRocks orders table")
        deadline = monotonic() + 180
        while monotonic() < deadline:
            result = _admin_query("SHOW COLUMNS FROM rowside_demo.orders;")
            if result.returncode == 0:
                existing = _column_types(result.stdout)
                if all(name in existing for name, _ in ORDER_COLUMNS):
                    break
            sleep(3)
        else:
            raise ValueError("The StarRocks orders schema change did not finish")
    if existing["priority"] in {"boolean", "bool"}:
        if _admin_query(f"DROP TABLE IF EXISTS {PRIORITY_UPGRADE_TABLE};").returncode:
            raise ValueError("Could not clean up the StarRocks priority upgrade table")
    elif existing["priority"].startswith("varchar"):
        _upgrade_text_priority()
    else:
        raise ValueError("The StarRocks priority column has an unexpected type")


def _upgrade_text_priority() -> None:
    invalid = _admin_query(
        "SELECT count(*) FROM rowside_demo.orders WHERE priority IS NOT NULL "
        "AND priority NOT IN ('High', 'Normal', 'Low');"
    )
    if invalid.returncode or invalid.stdout.strip() != b"0":
        raise ValueError("The StarRocks priority column has unexpected values")
    if _admin_query(f"DROP TABLE IF EXISTS {PRIORITY_UPGRADE_TABLE};").returncode:
        raise ValueError("Could not prepare the StarRocks priority upgrade")
    if _admin_query(_orders_table_sql(PRIORITY_UPGRADE_TABLE)).returncode:
        raise ValueError("Could not create the StarRocks priority upgrade table")
    columns = ", ".join(ORDER_INSERT_COLUMNS)
    source = ", ".join(ORDER_INSERT_COLUMNS[:-1])
    copied = _admin_query(
        f"INSERT INTO {PRIORITY_UPGRADE_TABLE} ({columns}) "
        f"SELECT {source}, CASE WHEN priority IS NULL THEN NULL WHEN priority = 'High' THEN true ELSE false END "
        "FROM rowside_demo.orders;"
    )
    if copied.returncode:
        raise ValueError("Could not copy the StarRocks orders into the boolean table")
    old_count = _admin_query("SELECT count(*) FROM rowside_demo.orders;")
    new_count = _admin_query(f"SELECT count(*) FROM {PRIORITY_UPGRADE_TABLE};")
    if old_count.returncode or new_count.returncode or old_count.stdout != new_count.stdout:
        raise ValueError("The StarRocks priority upgrade did not preserve every order")
    if _admin_query(f"ALTER TABLE rowside_demo.orders SWAP WITH {PRIORITY_UPGRADE_TABLE.split('.')[-1]};").returncode:
        raise ValueError("Could not swap in the boolean StarRocks orders table")
    if _admin_query(f"DROP TABLE {PRIORITY_UPGRADE_TABLE};").returncode:
        raise ValueError("Could not clean up the old StarRocks orders table")


def _orders_table_sql(name: str, *, if_not_exists: bool = False) -> str:
    condition = "IF NOT EXISTS " if if_not_exists else ""
    columns = ", ".join(f"{column} {definition}" for column, definition in ORDER_COLUMNS)
    return (
        f"CREATE TABLE {condition}{name} ("
        "order_id BIGINT, customer_name VARCHAR(80), status VARCHAR(20), "
        f"amount DECIMAL(12,2), placed_at DATETIME, big_value LARGEINT, payload JSON, {columns}) "
        "DUPLICATE KEY(order_id) DISTRIBUTED BY HASH(order_id) BUCKETS 4 "
        'PROPERTIES ("replication_num" = "1");'
    )


def _column_types(output: bytes) -> dict[str, str]:
    columns = {}
    for line in output.splitlines():
        parts = line.split(b"\t")
        if len(parts) > 1:
            columns[parts[0].decode()] = parts[1].decode().lower()
    return columns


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
    denied = _reader_query(secret, "CREATE TABLE rowside_demo.denied (value INT);")
    if denied.returncode == 0 or b"denied" not in denied.stderr.lower():
        raise ValueError("The demo reader has write privileges")
    hidden = _reader_query(secret, "SELECT * FROM rowside_demo.private_orders;")
    if hidden.returncode == 0 or b"denied" not in hidden.stderr.lower():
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
    if len(secret) < 32:
        raise ValueError("The ignored StarRocks reader secret is incomplete")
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


def _sql_literal(value: str) -> str:
    return "'" + value.replace("'", "''") + "'"


if __name__ == "__main__":
    raise SystemExit(main())
