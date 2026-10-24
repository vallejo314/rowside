"""Validate one PostgreSQL read and stream it into a bounded local snapshot."""

import json
from collections.abc import Sequence
from datetime import date, datetime, time
from decimal import Decimal
from time import monotonic
from typing import Any
from uuid import UUID, uuid4

import duckdb
import postgast
import psycopg

from rowside.data.pg_snapshot import PgSnapshotStore
from rowside.data.snapshot_query import fetch_snapshot_rows
from rowside.data.sql_identifiers import quoted_identifier
from rowside.data.sql_snapshot import SqlSnapshot
from rowside.domain.db_query import DatabaseAccessDenied, DatabaseQueryInterrupted, DatabaseSourceUnavailable
from rowside.domain.query_errors import InvalidSqlError, SqlSnapshotTooLargeError
from rowside.domain.row_request import RowRequest
from rowside.domain.schema import Column

MAX_PG_ROWS = 10_000
MAX_PG_COLUMNS = 128
MAX_PG_RESULT_BYTES = 16 * 1024 * 1024
MAX_PG_CELL_BYTES = 256 * 1024
MAX_PG_ROW_BYTES = 2 * 1024 * 1024
PG_FETCH_ROWS = 1
PG_TIMEOUT_MS = 15_000
PG_TOTAL_SECONDS = 25

_SAFE_FUNCTIONS = frozenset(
    {
        "abs",
        "avg",
        "btrim",
        "ceil",
        "ceiling",
        "char_length",
        "count",
        "date_part",
        "date_trunc",
        "floor",
        "greatest",
        "least",
        "left",
        "length",
        "lower",
        "ltrim",
        "max",
        "min",
        "nullif",
        "round",
        "rtrim",
        "substring",
        "sum",
        "to_char",
        "trim",
        "upper",
    }
)

_PG_TYPES: dict[int, str] = {
    16: "BOOLEAN",
    17: "BLOB",
    20: "BIGINT",
    21: "SMALLINT",
    23: "INTEGER",
    25: "VARCHAR",
    700: "FLOAT",
    701: "DOUBLE",
    1042: "VARCHAR",
    1043: "VARCHAR",
    1082: "DATE",
    1083: "TIME",
    1114: "TIMESTAMP",
    1184: "TIMESTAMPTZ",
    2950: "UUID",
    114: "JSON",
    3802: "JSON",
}


def validate_pg_read(sql: str) -> str:
    """Normalize one accepted SELECT for the server-side transfer guard.

    Returns:
        SQL without comments or a statement terminator, ready to embed as a subquery.

    Raises:
        InvalidSqlError: If the query violates the reader's SQL policy.
    """
    try:
        tree = postgast.parse(sql)
    except postgast.PgQueryError as error:
        raise InvalidSqlError("PostgreSQL could not parse this query") from error
    if len(tree.stmts) != 1 or tree.stmts[0].stmt.WhichOneof("node") != "select_stmt":
        raise InvalidSqlError("Run one SELECT statement")
    for _field, node in postgast.walk(tree):
        kind = type(node).__name__
        if kind in {"IntoClause", "LockingClause"} or (kind.endswith("Stmt") and kind not in {"RawStmt", "SelectStmt"}):
            raise InvalidSqlError("Query contains a write-capable clause")
        if kind == "RangeVar":
            if node.schemaname in {"pg_catalog", "information_schema"} or (
                not node.schemaname and node.relname.startswith("pg_")
            ):
                raise InvalidSqlError("System catalog relations are unavailable in read queries")
        if kind == "FuncCall" and not _safe_function(node):
            raise InvalidSqlError("Query calls a function outside the read allowlist")
        if kind == "A_Expr" and any(part.string.sval == "||" for part in node.name):
            raise InvalidSqlError("String and array concatenation are unavailable in read queries")
    return postgast.deparse(tree)


def materialize_pg_read(
    connection: psycopg.Connection[Any],
    sql: str,
    *,
    owner: str,
    viewer_key: str,
    resource_id: str,
    store: PgSnapshotStore,
    first_page: RowRequest | None = None,
) -> str:
    """Fetch a server cursor in bounded batches and publish only a complete snapshot."""
    normalized_sql = validate_pg_read(sql)
    result_id = uuid4().hex
    deadline = monotonic() + PG_TOTAL_SECONDS
    local = store.new_connection(result_id)
    published = False
    size = 0
    count = 0
    try:
        with connection.transaction():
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
                raise DatabaseAccessDenied("Reader role can execute untrusted source functions")
            with connection.cursor(name=f"rowside_describe_{result_id}") as cursor:
                cursor.execute(normalized_sql)
                description = cursor.description
                if description is None:
                    raise InvalidSqlError("Query must return columns")
                source_columns = tuple(description)
            columns = tuple(Column(name=item.name, data_type=_column_type(item)) for item in source_columns)
            if not columns or len(columns) > MAX_PG_COLUMNS:
                raise SqlSnapshotTooLargeError(f"Result supports 1 to {MAX_PG_COLUMNS} columns")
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
                raise DatabaseQueryInterrupted("Read query exceeded its total deadline")
            guarded_sql = _guarded_query(normalized_sql, source_columns, guard_column)
            with connection.cursor(name=f"rowside_{result_id}") as cursor:
                cursor.execute(guarded_sql)
                while rows := cursor.fetchmany(PG_FETCH_ROWS):
                    if monotonic() >= deadline:
                        raise DatabaseQueryInterrupted("Read query exceeded its total deadline")
                    batch: list[tuple[object, ...]] = []
                    for row in rows:
                        if row[-1] == 1:
                            raise SqlSnapshotTooLargeError("Result contains a cell over 256 KiB")
                        if row[-1] == 2:
                            raise SqlSnapshotTooLargeError("Result contains a row over 2 MiB")
                        count += 1
                        if count > MAX_PG_ROWS:
                            raise SqlSnapshotTooLargeError(
                                f"Query returns more than {MAX_PG_ROWS:,} rows. "
                                "Add WHERE or LIMIT to run and export a smaller result."
                            )
                        values = tuple(
                            _snapshot_value(value, column) for value, column in zip(row[:-1], columns, strict=True)
                        )
                        for value in values:
                            cell_size = _cell_bytes(value)
                            if cell_size > MAX_PG_CELL_BYTES:
                                raise SqlSnapshotTooLargeError("Result contains a cell over 256 KiB")
                            size += cell_size
                        if size > MAX_PG_RESULT_BYTES:
                            raise SqlSnapshotTooLargeError("Result exceeds 16 MiB; narrow the query")
                        batch.append((count, *values))
                    local.executemany(insert, batch)
                    if monotonic() >= deadline:
                        raise DatabaseQueryInterrupted("Read query exceeded its total deadline")
        if first_page is not None:
            candidate = SqlSnapshot(
                result_id=result_id, columns=columns, table_name=table_name, order_column=order_column
            )
            fetch_snapshot_rows(first_page, candidate, connection=local)
        store.publish(
            owner=owner,
            viewer_key=viewer_key,
            resource_id=resource_id,
            result_id=result_id,
            columns=columns,
            table_name=table_name,
            order_column=order_column,
            connection=local,
            size_bytes=size,
        )
        published = True
        return result_id
    except psycopg.errors.QueryCanceled as error:
        raise DatabaseQueryInterrupted("PostgreSQL read was interrupted") from error
    except psycopg.errors.InsufficientPrivilege as error:
        raise DatabaseAccessDenied("The reader role cannot access this database object") from error
    except psycopg.OperationalError as error:
        raise DatabaseSourceUnavailable("Database connection was lost") from error
    except (psycopg.Error, duckdb.Error) as error:
        raise InvalidSqlError("PostgreSQL could not complete this read query") from error
    finally:
        if not published:
            local.close()


def _safe_function(node: Any) -> bool:
    names = [part.string.sval for part in node.funcname]
    if len(names) == 1:
        return names[0] in _SAFE_FUNCTIONS
    return len(names) == 2 and names[0] == "pg_catalog" and names[1] in _SAFE_FUNCTIONS


def _guarded_query(sql: str, columns: Sequence[psycopg.Column], marker: str) -> str:
    """Keep oversized values on the server while preserving result types."""
    projections: list[str] = []
    sizes: list[str] = []
    measurements: list[str] = []
    for index, item in enumerate(columns):
        name = quoted_identifier(item.name)
        value = f"q.{name}"
        measured = value if item.type_code == 17 else f"{value}::text"
        size = quoted_identifier(f"size_{index}")
        measurements.append(f"COALESCE(octet_length({measured}), 0)::bigint AS {size}")
        sizes.append(f"spv_sizes.{size}")
        projections.append(f"CASE WHEN spv_limit.accepted THEN {value} ELSE NULL END AS {name}")
    cell_ok = " AND ".join(f"{size} <= {MAX_PG_CELL_BYTES}" for size in sizes)
    row_ok = f"({' + '.join(sizes)}) <= {MAX_PG_ROW_BYTES}"
    marker_sql = "CASE WHEN NOT spv_limit.cell_ok THEN 1 WHEN NOT spv_limit.row_ok THEN 2 ELSE 0 END"
    return (
        f"SELECT {', '.join(projections)}, {marker_sql} AS {quoted_identifier(marker)} "
        f"FROM ({sql}) AS q "
        f"CROSS JOIN LATERAL (SELECT {', '.join(measurements)} OFFSET 0) AS spv_sizes "
        f"CROSS JOIN LATERAL (SELECT ({cell_ok}) AS cell_ok, {row_ok} AS row_ok, "
        f"({cell_ok}) AND {row_ok} AS accepted OFFSET 0) AS spv_limit"
    )


def _column_type(item: psycopg.Column) -> str:
    if item.type_code == 1700:
        if item.precision is not None and item.scale is not None:
            if 1 <= item.precision <= 38 and 0 <= item.scale <= item.precision:
                return f"DECIMAL({item.precision},{item.scale})"
        return "VARCHAR"
    return _PG_TYPES.get(item.type_code, "VARCHAR")


def _snapshot_value(value: object, column: Column) -> object:
    if value is None:
        return None
    if column.data_type == "JSON":
        return json.dumps(value, ensure_ascii=False, default=str) if not isinstance(value, str) else value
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
    if isinstance(value, (Decimal, datetime, date, time, UUID)):
        return len(str(value).encode("utf-8"))
    return len(str(value).encode("utf-8"))
