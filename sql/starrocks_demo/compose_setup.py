"""Seed the local StarRocks service after Compose marks it healthy."""

import json
import os
import re
import subprocess
from pathlib import Path
from time import monotonic, sleep

READER_SECRET = Path("/local/starrocks-demo-reader.secret")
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


def main() -> None:
    """Create the fixture and its read-only account on every Compose start."""
    password = os.environ["ROWSIDE_STARROCKS_READER_PASSWORD"]
    if not re.fullmatch(r"[A-Za-z0-9_-]{16,}", password):
        raise ValueError("The StarRocks reader password must have at least 16 letters, digits, underscores, or hyphens")
    _run("CREATE DATABASE IF NOT EXISTS rowside_demo;")
    _run(_orders_table_sql("rowside_demo.orders", if_not_exists=True), retry_capacity=True)
    _ensure_orders_columns()
    _run(
        "CREATE TABLE IF NOT EXISTS rowside_demo.private_orders (order_id BIGINT) "
        "DUPLICATE KEY(order_id) DISTRIBUTED BY HASH(order_id) BUCKETS 1 "
        'PROPERTIES ("replication_num" = "1");',
        retry_capacity=True,
    )
    _run(f"CREATE USER IF NOT EXISTS 'rowside_reader'@'%' IDENTIFIED BY '{password}';")
    _run(f"ALTER USER 'rowside_reader'@'%' IDENTIFIED BY '{password}';")
    _run("GRANT SELECT ON TABLE rowside_demo.orders TO USER 'rowside_reader'@'%';")
    count = _query("SELECT count(*) FROM rowside_demo.orders;")
    if count.returncode or count.stdout.decode().strip() not in {"0", "240"}:
        raise RuntimeError("The StarRocks fixture has an unexpected row count")
    if count.stdout.decode().strip() == "0":
        _run(_fixture_insert())
    count = _query("SELECT count(*) FROM rowside_demo.orders;")
    if count.returncode or count.stdout.decode().strip() != "240":
        raise RuntimeError("The StarRocks fixture did not load 240 rows")
    reader_count = _reader_query(password, "SELECT count(*) FROM rowside_demo.orders;")
    if reader_count.returncode or reader_count.stdout.decode().strip() != "240":
        raise RuntimeError("The StarRocks reader cannot see 240 orders")
    for statement in (
        "CREATE TABLE rowside_demo.denied (value INT);",
        "INSERT INTO rowside_demo.orders SELECT * FROM rowside_demo.orders WHERE false;",
        "SELECT * FROM rowside_demo.private_orders;",
    ):
        denied = _reader_query(password, statement)
        if denied.returncode == 0 or b"denied" not in denied.stderr.lower():
            raise RuntimeError("The StarRocks reader has broader access than intended")
    READER_SECRET.write_text(password + "\n", encoding="utf-8")
    READER_SECRET.chmod(0o600)
    print("StarRocks demo ready: 240 synthetic orders.", flush=True)


def _run(statement: str, *, retry_capacity: bool = False) -> None:
    deadline = monotonic() + 180 if retry_capacity else monotonic()
    while True:
        result = _query(statement)
        if result.returncode == 0:
            return
        starting = any(
            marker in result.stderr.lower()
            for marker in (b"no available capacity", b"without enough disk space", b"alive backend is []")
        )
        if not retry_capacity or not starting or monotonic() >= deadline:
            raise RuntimeError(result.stderr.decode("utf-8", errors="replace"))
        sleep(3)


def _ensure_orders_columns() -> None:
    result = _query("SHOW COLUMNS FROM rowside_demo.orders;")
    if result.returncode:
        raise RuntimeError(result.stderr.decode("utf-8", errors="replace"))
    existing = _column_types(result.stdout)
    missing = [(name, definition) for name, definition in ORDER_COLUMNS if name not in existing]
    if missing:
        additions = ", ".join(f"{name} {definition}" for name, definition in missing)
        _run(f"ALTER TABLE rowside_demo.orders ADD COLUMN ({additions});")
        deadline = monotonic() + 180
        while monotonic() < deadline:
            result = _query("SHOW COLUMNS FROM rowside_demo.orders;")
            if result.returncode == 0:
                existing = _column_types(result.stdout)
                if all(name in existing for name, _ in ORDER_COLUMNS):
                    break
            sleep(3)
        else:
            raise RuntimeError("The StarRocks orders schema change did not finish")
    if existing["priority"] in {"boolean", "bool"}:
        _run(f"DROP TABLE IF EXISTS {PRIORITY_UPGRADE_TABLE};")
    elif existing["priority"].startswith("varchar"):
        _upgrade_text_priority()
    else:
        raise RuntimeError("The StarRocks priority column has an unexpected type")


def _upgrade_text_priority() -> None:
    invalid = _query(
        "SELECT count(*) FROM rowside_demo.orders WHERE priority IS NOT NULL "
        "AND priority NOT IN ('High', 'Normal', 'Low');"
    )
    if invalid.returncode or invalid.stdout.strip() != b"0":
        raise RuntimeError("The StarRocks priority column has unexpected values")
    _run(f"DROP TABLE IF EXISTS {PRIORITY_UPGRADE_TABLE};")
    _run(_orders_table_sql(PRIORITY_UPGRADE_TABLE), retry_capacity=True)
    columns = ", ".join(ORDER_INSERT_COLUMNS)
    source = ", ".join(ORDER_INSERT_COLUMNS[:-1])
    _run(
        f"INSERT INTO {PRIORITY_UPGRADE_TABLE} ({columns}) "
        f"SELECT {source}, CASE WHEN priority IS NULL THEN NULL WHEN priority = 'High' THEN true ELSE false END "
        "FROM rowside_demo.orders;"
    )
    old_count = _query("SELECT count(*) FROM rowside_demo.orders;")
    new_count = _query(f"SELECT count(*) FROM {PRIORITY_UPGRADE_TABLE};")
    if old_count.returncode or new_count.returncode or old_count.stdout != new_count.stdout:
        raise RuntimeError("The StarRocks priority upgrade did not preserve every order")
    _run(f"ALTER TABLE rowside_demo.orders SWAP WITH {PRIORITY_UPGRADE_TABLE.split('.')[-1]};")
    _run(f"DROP TABLE {PRIORITY_UPGRADE_TABLE};")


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


def _query(statement: str) -> subprocess.CompletedProcess[bytes]:
    return subprocess.run(
        ["mysql", "-h", "127.0.0.1", "-P", "9030", "-u", "root", "-N", "-B", "-s"],
        input=statement.encode("utf-8"),
        capture_output=True,
        check=False,
    )


def _reader_query(password: str, statement: str) -> subprocess.CompletedProcess[bytes]:
    environment = {**os.environ, "MYSQL_PWD": password}
    return subprocess.run(
        ["mysql", "-h", "127.0.0.1", "-P", "9030", "-u", "rowside_reader", "-D", "rowside_demo", "-N", "-B", "-s"],
        input=statement.encode("utf-8"),
        env=environment,
        capture_output=True,
        check=False,
    )


def _fixture_insert() -> str:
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
            f"({index}, '{name}', '{status}', {amount}, "
            f"'2026-10-{(index % 28) + 1:02d} 12:30:00', {large}, "
            f"parse_json('{payload}'), '{region}', '{channel}', {1 + index % 5}, "
            f"{index * 23 % 1500 / 100:.2f}, {priority})"
        )
    return (
        "INSERT INTO rowside_demo.orders (" + ", ".join(ORDER_INSERT_COLUMNS) + ") VALUES " + ",\n".join(values) + ";"
    )


if __name__ == "__main__":
    main()
