"""Server-guarded PostgreSQL snapshot builder (`materialize_pg_read`).

Validates read-only SQL, configures a restricted read transaction, streams
server-size-checked rows into a per-snapshot DuckDB connection, and publishes
the finished result into `DatabaseSnapshotStore`.
"""

import json
from collections.abc import Sequence
from time import monotonic
from typing import Any
from uuid import uuid4

import duckdb
import psycopg
from psycopg.postgres import types as pg_types

from rowside.data.database_read_policy import (
    CELL_LIMIT_MESSAGE,
    MAX_CELL_BYTES,
    MAX_COLUMNS,
    MAX_RESULT_BYTES,
    MAX_ROW_BYTES,
    MAX_ROWS,
    RESULT_LIMIT_MESSAGE,
    ROW_LIMIT_MESSAGE,
    TOTAL_SECONDS,
    row_limit_message,
)
from rowside.data.db_snapshot import DatabaseSnapshotStore
from rowside.data.pg_query import validate_pg_read
from rowside.data.snapshot_query import fetch_snapshot_rows
from rowside.data.sql_identifiers import quoted_identifier
from rowside.data.sql_snapshot import SqlSnapshot
from rowside.domain.db_query import (
    DatabaseAccessDeniedError,
    DatabaseQueryInterruptedError,
    DatabaseSourceUnavailableError,
)
from rowside.domain.query_errors import InvalidSqlError, SqlSnapshotTooLargeError
from rowside.domain.row_request import RowRequest
from rowside.domain.schema import Column

# Fetch one guarded row at a time to bound client-side buffering.
PG_FETCH_ROWS = 1
PG_TIMEOUT_MS = 15_000
_CELL_LIMIT_FLAG = 1
_ROW_LIMIT_FLAG = 2
_PG_BYTEA_OID = pg_types["bytea"].oid
_PG_NUMERIC_OID = pg_types["numeric"].oid

_PG_TYPES: dict[int, str] = {
    pg_types["bool"].oid: "BOOLEAN",
    _PG_BYTEA_OID: "BLOB",
    pg_types["int8"].oid: "BIGINT",
    pg_types["int2"].oid: "SMALLINT",
    pg_types["int4"].oid: "INTEGER",
    pg_types["text"].oid: "VARCHAR",
    pg_types["float4"].oid: "FLOAT",
    pg_types["float8"].oid: "DOUBLE",
    pg_types["bpchar"].oid: "VARCHAR",
    pg_types["varchar"].oid: "VARCHAR",
    pg_types["date"].oid: "DATE",
    pg_types["time"].oid: "TIME",
    pg_types["timestamp"].oid: "TIMESTAMP",
    pg_types["timestamptz"].oid: "TIMESTAMPTZ",
    pg_types["uuid"].oid: "UUID",
    pg_types["json"].oid: "JSON",
    pg_types["jsonb"].oid: "JSON",
}


def materialize_pg_read(
    connection: psycopg.Connection[Any],
    sql: str,
    *,
    owner: str,
    viewer_key: str,
    resource_id: str,
    store: DatabaseSnapshotStore,
    first_page: RowRequest | None = None,
) -> str:
    """Execute a guarded PostgreSQL read and publish its DuckDB snapshot to `store`.

    Validates `sql` via `validate_pg_read`, opens a `READ ONLY` transaction
    (`statement_timeout = PG_TIMEOUT_MS`, `work_mem = '4MB'`, parallel workers
    disabled, `search_path = pg_catalog, public`), and verifies the reader role
    cannot execute functions outside `pg_catalog` and `information_schema`.

    Describes columns via a server-side cursor, then streams `PG_FETCH_ROWS`
    (1) row at a time from a wrapped query that measures cell and row byte
    lengths on the server and masks oversized rows to `NULL` before wire
    transfer. Enforces `database_read_policy` row, column, cell, row-byte,
    total-byte, and `TOTAL_SECONDS` deadline limits.

    The caller retains ownership of `connection`, and its transaction ends
    before `first_page` validation and publication. When `first_page` is given,
    its sorts and filters are validated against the local snapshot before
    calling `store.publish`, leaving existing snapshots untouched on failure.
    Successful publication transfers ownership of the local DuckDB connection
    to `store`; any failure closes it here.

    Returns:
        The published `result_id`, scoped to `owner` and `resource_id`.

    Raises:
        InvalidSqlError: If `sql` violates the read policy, returns no result
            set description or duplicate/conflicting columns, fails `first_page`
            validation, or triggers a general PostgreSQL or DuckDB error.
        SqlSnapshotTooLargeError: If the result has zero columns or exceeds
            column, row, cell, row-byte, result-byte, or store snapshot budgets.
        DatabaseAccessDeniedError: If the reader role lacks privilege on an
            object or can execute untrusted source functions.
        DatabaseQueryInterruptedError: If PostgreSQL cancels the query or the
            `TOTAL_SECONDS` deadline expires.
        DatabaseSourceUnavailableError: If `connection` fails with a
            `psycopg.OperationalError` other than `QueryCanceled`.
    """
    normalized_sql = validate_pg_read(sql)
    result_id = uuid4().hex
    deadline = monotonic() + TOTAL_SECONDS
    local = store.new_connection(result_id)
    published = False
    try:
        with connection.transaction():
            _configure_read_transaction(connection)
            with connection.cursor(name=f"rowside_describe_{result_id}") as cursor:
                cursor.execute(normalized_sql)
                description = cursor.description
                if description is None:
                    raise InvalidSqlError("Query must return columns")
                source_columns = tuple(description)

            columns = tuple(Column(name=item.name, data_type=_column_type(item)) for item in source_columns)
            if not columns or len(columns) > MAX_COLUMNS:
                raise SqlSnapshotTooLargeError(f"Result supports 1 to {MAX_COLUMNS} columns")
            if len({column.name.casefold() for column in columns}) != len(columns):
                raise InvalidSqlError("Query result columns need unique names; add AS aliases")
            order_column = f"spv_order_{result_id}"
            guard_column = f"spv_guard_{result_id}"
            if {order_column.casefold(), guard_column.casefold()} & {column.name.casefold() for column in columns}:
                raise InvalidSqlError("Query column conflicts with internal result ordering")

            table_name = f"spv_result_{result_id}"
            declarations = ", ".join(f"{quoted_identifier(column.name)} {column.data_type}" for column in columns)
            local.execute(
                f"CREATE TABLE {quoted_identifier(table_name)} "
                f"({quoted_identifier(order_column)} BIGINT, {declarations})"
            )
            placeholders = ", ".join("?" for _ in range(len(columns) + 1))
            insert = f"INSERT INTO {quoted_identifier(table_name)} VALUES ({placeholders})"
            if monotonic() >= deadline:
                raise DatabaseQueryInterruptedError("Read query exceeded its total deadline")
            guarded_sql = _guarded_query(normalized_sql, source_columns, guard_column)
            with connection.cursor(name=f"rowside_{result_id}") as cursor:
                cursor.execute(guarded_sql)
                size_bytes = _copy_rows(cursor, local, columns, insert, deadline)

        if first_page is not None:
            candidate = SqlSnapshot(
                result_id=result_id, columns=columns, table_name=table_name, order_column=order_column
            )
            fetch_snapshot_rows(first_page, candidate, connection=local)
        if monotonic() >= deadline:
            raise DatabaseQueryInterruptedError("Read query exceeded its total deadline")
        store.publish(
            owner=owner,
            viewer_key=viewer_key,
            resource_id=resource_id,
            result_id=result_id,
            columns=columns,
            table_name=table_name,
            order_column=order_column,
            connection=local,
            size_bytes=size_bytes,
        )
        published = True
        return result_id
    except psycopg.errors.QueryCanceled as error:
        raise DatabaseQueryInterruptedError("PostgreSQL read was interrupted") from error
    except psycopg.errors.InsufficientPrivilege as error:
        raise DatabaseAccessDeniedError("The reader role cannot access this database object") from error
    except psycopg.OperationalError as error:
        raise DatabaseSourceUnavailableError("Database connection was lost") from error
    except (psycopg.Error, duckdb.Error) as error:
        raise InvalidSqlError("PostgreSQL could not complete this read query") from error
    finally:
        if not published:
            local.close()


def _configure_read_transaction(connection: psycopg.Connection[Any]) -> None:
    """Restrict the current transaction and reject roles with untrusted functions."""
    connection.execute("SET TRANSACTION READ ONLY")
    connection.execute(f"SET LOCAL statement_timeout = {PG_TIMEOUT_MS}")
    connection.execute("SET LOCAL work_mem = '4MB'")
    connection.execute("SET LOCAL max_parallel_workers_per_gather = 0")
    connection.execute("SET LOCAL search_path = pg_catalog, public")
    unsafe = connection.execute(
        "SELECT EXISTS (SELECT 1 FROM pg_catalog.pg_proc AS p "
        "JOIN pg_catalog.pg_namespace AS n ON n.oid = p.pronamespace "
        "WHERE n.nspname NOT IN ('pg_catalog', 'information_schema') "
        "AND has_function_privilege(p.oid, 'EXECUTE'))"
    ).fetchone()
    if unsafe is None or unsafe[0]:
        raise DatabaseAccessDeniedError("Reader role can execute untrusted source functions")


def _copy_rows(
    cursor: psycopg.ServerCursor[Any],
    local: duckdb.DuckDBPyConnection,
    columns: tuple[Column, ...],
    insert: str,
    deadline: float,
) -> int:
    """Copy guarded batches and return the bytes charged to the result-size limit.

    The count follows the policy's value-size calculation. It does not measure
    DuckDB's memory or disk usage.
    """
    size_bytes = 0
    row_count = 0
    while rows := cursor.fetchmany(PG_FETCH_ROWS):
        if monotonic() >= deadline:
            raise DatabaseQueryInterruptedError("Read query exceeded its total deadline")
        batch: list[tuple[object, ...]] = []
        for row in rows:
            if row[-1] == _CELL_LIMIT_FLAG:
                raise SqlSnapshotTooLargeError(CELL_LIMIT_MESSAGE)
            if row[-1] == _ROW_LIMIT_FLAG:
                raise SqlSnapshotTooLargeError(ROW_LIMIT_MESSAGE)
            row_count += 1
            if row_count > MAX_ROWS:
                raise SqlSnapshotTooLargeError(row_limit_message(MAX_ROWS))
            values = tuple(_snapshot_value(value, column) for value, column in zip(row[:-1], columns, strict=True))
            for value in values:
                cell_size = _cell_bytes(value)
                if cell_size > MAX_CELL_BYTES:
                    raise SqlSnapshotTooLargeError(CELL_LIMIT_MESSAGE)
                size_bytes += cell_size
            if size_bytes > MAX_RESULT_BYTES:
                raise SqlSnapshotTooLargeError(RESULT_LIMIT_MESSAGE)
            batch.append((row_count, *values))
        local.executemany(insert, batch)
        if monotonic() >= deadline:
            raise DatabaseQueryInterruptedError("Read query exceeded its total deadline")
    return size_bytes


def _guarded_query(sql: str, columns: Sequence[psycopg.Column], marker: str) -> str:
    """Keep oversized values on the server while preserving result types."""
    projections: list[str] = []
    sizes: list[str] = []
    measurements: list[str] = []
    for index, item in enumerate(columns):
        name = quoted_identifier(item.name)
        value = f"q.{name}"
        measured = value if item.type_code == _PG_BYTEA_OID else f"{value}::text"
        size = quoted_identifier(f"size_{index}")
        measurements.append(f"COALESCE(octet_length({measured}), 0)::bigint AS {size}")
        sizes.append(f"spv_sizes.{size}")
        projections.append(f"CASE WHEN spv_limit.accepted THEN {value} ELSE NULL END AS {name}")
    cell_ok = " AND ".join(f"{size} <= {MAX_CELL_BYTES}" for size in sizes)
    row_ok = f"({' + '.join(sizes)}) <= {MAX_ROW_BYTES}"
    marker_sql = (
        f"CASE WHEN NOT spv_limit.cell_ok THEN {_CELL_LIMIT_FLAG} "
        f"WHEN NOT spv_limit.row_ok THEN {_ROW_LIMIT_FLAG} ELSE 0 END"
    )
    return (
        f"SELECT {', '.join(projections)}, {marker_sql} AS {quoted_identifier(marker)} "
        f"FROM ({sql}) AS q "
        f"CROSS JOIN LATERAL (SELECT {', '.join(measurements)} OFFSET 0) AS spv_sizes "
        f"CROSS JOIN LATERAL (SELECT ({cell_ok}) AS cell_ok, {row_ok} AS row_ok, "
        f"({cell_ok}) AND {row_ok} AS accepted OFFSET 0) AS spv_limit"
    )


def _column_type(item: psycopg.Column) -> str:
    if item.type_code == _PG_NUMERIC_OID:
        if item.precision is not None and item.scale is not None:
            if 1 <= item.precision <= 38 and 0 <= item.scale <= item.precision:
                return f"DECIMAL({item.precision},{item.scale})"
        return "VARCHAR"
    return _PG_TYPES.get(item.type_code, "VARCHAR")


def _snapshot_value(value: object, column: Column) -> object:
    if value is None:
        return None
    if column.data_type == "JSON":
        return json.dumps(value, ensure_ascii=False, default=str)
    if column.data_type == "BLOB":
        return bytes(value) if isinstance(value, (bytes, bytearray, memoryview)) else value
    if column.data_type == "VARCHAR" and not isinstance(value, str):
        return str(value)
    return value


def _cell_bytes(value: object) -> int:
    if value is None:
        return 1
    if isinstance(value, (bytes, bytearray)):
        return len(value)
    return len(str(value).encode("utf-8"))
