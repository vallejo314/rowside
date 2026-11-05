"""Seed the local StarRocks service after Compose marks it healthy."""

import json
import os
import re
import subprocess
from pathlib import Path
from time import monotonic, sleep

READER_SECRET = Path("/local/starrocks-demo-reader.secret")


def main() -> None:
    """Create the fixture and its read-only account on every Compose start."""
    password = os.environ["ROWSIDE_STARROCKS_READER_PASSWORD"]
    if not re.fullmatch(r"[A-Za-z0-9_-]{16,}", password):
        raise ValueError("The StarRocks reader password must have at least 16 letters, digits, underscores, or hyphens")
    _run("CREATE DATABASE IF NOT EXISTS rowside_demo;")
    _run(
        "CREATE TABLE IF NOT EXISTS rowside_demo.orders ("
        "order_id BIGINT, customer_name VARCHAR(80), status VARCHAR(20), "
        "amount DECIMAL(12,2), placed_at DATETIME, big_value LARGEINT, payload JSON) "
        "DUPLICATE KEY(order_id) DISTRIBUTED BY HASH(order_id) BUCKETS 4 "
        'PROPERTIES ("replication_num" = "1");',
        retry_capacity=True,
    )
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
        values.append(
            f"({index}, '{name}', '{status}', {amount}, "
            f"'2026-10-{(index % 28) + 1:02d} 12:30:00', {large}, "
            f"parse_json('{payload}'))"
        )
    return "INSERT INTO rowside_demo.orders VALUES " + ",\n".join(values) + ";"


if __name__ == "__main__":
    main()
