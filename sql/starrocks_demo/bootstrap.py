"""Standard-library StarRocks demo fixture bootstrapper.

Owns the `rowside_demo` schema, 240 synthetic orders, column additions,
priority-type table swaps, and the `rowside_reader` SELECT grant. Stays
stdlib-only so the Compose setup sidecar can run it without installing Rowside.
"""

import json
import subprocess
from collections.abc import Callable
from time import monotonic, sleep

SqlQuery = Callable[[str], subprocess.CompletedProcess[bytes]]

_PRIORITY_UPGRADE_TABLE = "rowside_demo.orders_priority_upgrade"
_BASE_COLUMNS = (
    ("order_id", "BIGINT"),
    ("customer_name", "VARCHAR(80)"),
    ("status", "VARCHAR(20)"),
    ("amount", "DECIMAL(12,2)"),
    ("placed_at", "DATETIME"),
    ("big_value", "LARGEINT"),
    ("payload", "JSON"),
)
_ADDED_COLUMNS = (
    ("region", "VARCHAR(20) DEFAULT 'North'"),
    ("sales_channel", "VARCHAR(20) DEFAULT 'Online'"),
    ("quantity", "INT DEFAULT '1'"),
    ("shipping_cost", "DECIMAL(12,2) DEFAULT '0.00'"),
    ("priority", "BOOLEAN DEFAULT 'false'"),
)
_ORDER_COLUMNS = (*_BASE_COLUMNS, *_ADDED_COLUMNS)
_CAPACITY_ERRORS = (b"no available capacity", b"without enough disk space", b"alive backend is []")


def prepare_database(query: SqlQuery, reader_password: str) -> None:
    """Create or upgrade the 240-row `rowside_demo.orders` fixture and configure `rowside_reader`.

    Uses `query` to run admin SQL, retrying table creation up to 180 s on
    transient backend-startup capacity errors. Adds missing columns with
    `ALTER TABLE` (polling up to 180 s) and upgrades legacy `varchar`
    `priority` columns to `boolean` via table swap.

    Also creates `rowside_demo.private_orders` as an ungranted boundary table
    for callers to probe, sets `reader_password` on `'rowside_reader'@'%'`, and
    grants `SELECT` only on `rowside_demo.orders`.

    Raises:
        RuntimeError: If SQL fails, a schema upgrade times out, or the fixture
            has an unexpected schema, value, or row count.
    """
    _execute(query, "CREATE DATABASE IF NOT EXISTS rowside_demo;")
    _execute(query, _orders_table_sql("rowside_demo.orders", if_not_exists=True), retry_capacity=True)
    _upgrade_orders_schema(query)
    _execute(
        query,
        "CREATE TABLE IF NOT EXISTS rowside_demo.private_orders (order_id BIGINT) "
        "DUPLICATE KEY(order_id) DISTRIBUTED BY HASH(order_id) BUCKETS 1 "
        'PROPERTIES ("replication_num" = "1");',
        retry_capacity=True,
    )

    password = _sql_literal(reader_password)
    _execute(query, f"CREATE USER IF NOT EXISTS 'rowside_reader'@'%' IDENTIFIED BY {password};")
    _execute(query, f"ALTER USER 'rowside_reader'@'%' IDENTIFIED BY {password};")
    _execute(query, "GRANT SELECT ON TABLE rowside_demo.orders TO USER 'rowside_reader'@'%';")

    count = _execute(query, "SELECT count(*) FROM rowside_demo.orders;").strip()
    if count not in {b"0", b"240"}:
        raise RuntimeError("The StarRocks fixture has an unexpected row count")
    if count == b"0":
        _execute(query, _fixture_insert())
    if _execute(query, "SELECT count(*) FROM rowside_demo.orders;").strip() != b"240":
        raise RuntimeError("The StarRocks fixture did not load 240 rows")


def _upgrade_orders_schema(query: SqlQuery) -> None:
    columns = _column_types(_execute(query, "SHOW COLUMNS FROM rowside_demo.orders;"))
    missing = [(name, definition) for name, definition in _ADDED_COLUMNS if name not in columns]
    if missing:
        additions = ", ".join(f"{name} {definition}" for name, definition in missing)
        _execute(query, f"ALTER TABLE rowside_demo.orders ADD COLUMN ({additions});")
        columns = _wait_for_columns(query)

    if columns["priority"] in {"boolean", "bool"}:
        _execute(query, f"DROP TABLE IF EXISTS {_PRIORITY_UPGRADE_TABLE};")
    elif columns["priority"].startswith("varchar"):
        _upgrade_text_priority(query)
    else:
        raise RuntimeError("The StarRocks priority column has an unexpected type")


def _wait_for_columns(query: SqlQuery) -> dict[str, str]:
    deadline = monotonic() + 180
    while monotonic() < deadline:
        result = query("SHOW COLUMNS FROM rowside_demo.orders;")
        if result.returncode == 0:
            columns = _column_types(result.stdout)
            if all(name in columns for name, _ in _ADDED_COLUMNS):
                return columns
        sleep(3)
    raise RuntimeError("The StarRocks orders schema change did not finish")


def _upgrade_text_priority(query: SqlQuery) -> None:
    invalid = _execute(
        query,
        "SELECT count(*) FROM rowside_demo.orders WHERE priority IS NOT NULL "
        "AND priority NOT IN ('High', 'Normal', 'Low');",
    )
    if invalid.strip() != b"0":
        raise RuntimeError("The StarRocks priority column has unexpected values")

    _execute(query, f"DROP TABLE IF EXISTS {_PRIORITY_UPGRADE_TABLE};")
    _execute(query, _orders_table_sql(_PRIORITY_UPGRADE_TABLE), retry_capacity=True)
    columns = ", ".join(name for name, _ in _ORDER_COLUMNS)
    source = ", ".join(
        "CASE WHEN priority IS NULL THEN NULL WHEN priority = 'High' THEN true ELSE false END"
        if name == "priority"
        else name
        for name, _ in _ORDER_COLUMNS
    )
    _execute(query, f"INSERT INTO {_PRIORITY_UPGRADE_TABLE} ({columns}) SELECT {source} FROM rowside_demo.orders;")

    old_count = _execute(query, "SELECT count(*) FROM rowside_demo.orders;").strip()
    new_count = _execute(query, f"SELECT count(*) FROM {_PRIORITY_UPGRADE_TABLE};").strip()
    if old_count != new_count:
        raise RuntimeError("The StarRocks priority upgrade did not preserve every order")
    upgrade_name = _PRIORITY_UPGRADE_TABLE.split(".")[-1]
    _execute(query, f"ALTER TABLE rowside_demo.orders SWAP WITH {upgrade_name};")
    _execute(query, f"DROP TABLE {_PRIORITY_UPGRADE_TABLE};")


def _orders_table_sql(name: str, *, if_not_exists: bool = False) -> str:
    condition = "IF NOT EXISTS " if if_not_exists else ""
    columns = ", ".join(f"{column} {definition}" for column, definition in _ORDER_COLUMNS)
    return (
        f"CREATE TABLE {condition}{name} ({columns}) "
        "DUPLICATE KEY(order_id) DISTRIBUTED BY HASH(order_id) BUCKETS 4 "
        'PROPERTIES ("replication_num" = "1");'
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
            f"({index}, {_sql_literal(name)}, {_sql_literal(status)}, {amount}, "
            f"'2026-10-{(index % 28) + 1:02d} 12:30:00', {large}, "
            f"parse_json({_sql_literal(payload)}), {_sql_literal(region)}, {_sql_literal(channel)}, "
            f"{1 + index % 5}, {index * 23 % 1500 / 100:.2f}, {priority})"
        )
    columns = ", ".join(name for name, _ in _ORDER_COLUMNS)
    return f"INSERT INTO rowside_demo.orders ({columns}) VALUES " + ",\n".join(values) + ";"


def _column_types(output: bytes) -> dict[str, str]:
    columns = {}
    for line in output.splitlines():
        parts = line.split(b"\t")
        if len(parts) > 1:
            columns[parts[0].decode()] = parts[1].decode().lower()
    return columns


def _execute(query: SqlQuery, statement: str, *, retry_capacity: bool = False) -> bytes:
    deadline = monotonic() + 180
    while True:
        result = query(statement)
        if result.returncode == 0:
            return result.stdout
        starting = any(marker in result.stderr.lower() for marker in _CAPACITY_ERRORS)
        if not retry_capacity or not starting or monotonic() >= deadline:
            raise RuntimeError(result.stderr.decode("utf-8", errors="replace"))
        sleep(3)


def _sql_literal(value: str) -> str:
    return "'" + value.replace("'", "''") + "'"
