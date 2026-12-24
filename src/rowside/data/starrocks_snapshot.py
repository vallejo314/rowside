"""StarRocks snapshot builder (`materialize_starrocks_read`) over streaming PyMySQL cursors.

Validates scoped StarRocks SQL, describes output columns, streams server-guarded
rows via PyMySQL `SSCursor` into a local DuckDB snapshot connection, and
publishes the completed result into `DatabaseSnapshotStore`.
"""

import json
from collections.abc import Sequence
from time import monotonic
from uuid import uuid4

import duckdb
import pymysql
import sqlglot
from pymysql.constants import FIELD_TYPE
from pymysql.cursors import SSCursor
from sqlglot import exp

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
from rowside.data.snapshot_query import fetch_snapshot_rows
from rowside.data.sql_identifiers import quoted_identifier, starrocks_identifier
from rowside.data.sql_snapshot import SqlSnapshot
from rowside.data.starrocks_query import validate_starrocks_read
from rowside.domain.db_query import (
    DatabaseAccessDeniedError,
    DatabaseQueryInterruptedError,
    DatabaseSourceUnavailableError,
)
from rowside.domain.query_errors import InvalidSqlError, SqlSnapshotTooLargeError
from rowside.domain.row_request import RowRequest
from rowside.domain.schema import Column

_INSERT_BATCH_ROWS = 512
_CELL_LIMIT_FLAG = 1
_ROW_LIMIT_FLAG = 2


def materialize_starrocks_read(
    connection: pymysql.connections.Connection,
    sql: str,
    *,
    database: str,
    owner: str,
    viewer_key: str,
    resource_id: str,
    store: DatabaseSnapshotStore,
    first_page: RowRequest | None = None,
) -> str:
    """Execute a guarded StarRocks read and publish its DuckDB snapshot to `store`.

    Validates `sql` against `database` via `validate_starrocks_read`, describes
    output columns with a `LIMIT 0` wrapper, and runs a guarded `LIMIT
    MAX_ROWS + 1` query that lifts any top-level `ORDER BY` (which must
    reference output column names or 1-based positions) and measures cell and
    row byte lengths on the server, masking oversized rows to `NULL` before
    wire transfer.

    Streams rows unbuffered via `SSCursor` into the local DuckDB table in
    batches of 512, enforcing `database_read_policy` column, row, cell,
    row-byte, total-byte, and `TOTAL_SECONDS` deadline limits. When `first_page`
    is given, validates its sorts and filters against the local snapshot before
    calling `store.publish` so invalid requests do not disturb existing
    snapshots.

    The caller retains ownership of `connection`. Successful publication
    transfers ownership of the local DuckDB connection to `store`; any failure
    closes it here.

    Returns:
        The published `result_id`, scoped to `owner` and `resource_id`.

    Raises:
        InvalidSqlError: If `sql` violates the read policy, uses non-output
            `ORDER BY` expressions, has empty/duplicate/conflicting column
            names, fails `first_page` validation, or triggers a general PyMySQL
            or DuckDB error.
        SqlSnapshotTooLargeError: If the result has zero columns or exceeds
            column, row, cell, row-byte, result-byte, or store snapshot budgets.
        DatabaseAccessDeniedError: If StarRocks reports access or permission
            denied.
        DatabaseQueryInterruptedError: If a PyMySQL error reports a timeout
            (other than access/permission denied) or the `TOTAL_SECONDS`
            deadline expires.
        DatabaseSourceUnavailableError: If PyMySQL raises an operational error
            other than access denied or timeout.
    """
    normalized = validate_starrocks_read(sql, database)
    result_id = uuid4().hex
    deadline = monotonic() + TOTAL_SECONDS
    marker = f"spv_guard_{result_id}"
    local = store.new_connection(result_id)
    published = False
    try:
        with connection.cursor() as cursor:
            cursor.execute(f"SELECT * FROM ({normalized}) AS spv_describe LIMIT 0")
            description = cursor.description
        if description is None or not 0 < len(description) <= MAX_COLUMNS:
            raise SqlSnapshotTooLargeError(f"Result supports 1 to {MAX_COLUMNS} columns")
        names = tuple(str(item[0]) for item in description)
        if any(not name for name in names) or len({name.casefold() for name in names}) != len(names):
            raise InvalidSqlError("Query result columns need unique names; add AS aliases")
        if marker.casefold() in {name.casefold() for name in names}:
            raise InvalidSqlError("Query column conflicts with internal result ordering")
        guarded = _guarded_query(normalized, names, marker)
        columns = tuple(
            Column(name=name, data_type=_column_type(item)) for name, item in zip(names, description, strict=True)
        )
        table_name = f"spv_result_{result_id}"
        order_column = f"spv_order_{result_id}"
        declarations = ", ".join(f"{quoted_identifier(column.name)} {column.data_type}" for column in columns)
        local.execute(
            f"CREATE TABLE {quoted_identifier(table_name)} ({quoted_identifier(order_column)} BIGINT, {declarations})"
        )
        placeholders = ", ".join("?" for _ in range(len(columns) + 1))
        insert = f"INSERT INTO {quoted_identifier(table_name)} VALUES ({placeholders})"
        size = _copy_rows(connection, guarded, local=local, columns=columns, insert=insert, deadline=deadline)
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
    except pymysql.Error as error:
        message = str(error).casefold()
        if "access denied" in message or "permission denied" in message:
            raise DatabaseAccessDeniedError("Reader role cannot access this StarRocks object") from error
        if "timeout" in message or "timed out" in message:
            raise DatabaseQueryInterruptedError("StarRocks read exceeded its deadline") from error
        if isinstance(error, pymysql.OperationalError):
            raise DatabaseSourceUnavailableError("StarRocks read could not complete") from error
        raise InvalidSqlError("StarRocks could not complete this read query") from error
    except duckdb.Error as error:
        raise InvalidSqlError("StarRocks could not complete this read query") from error
    finally:
        if not published:
            local.close()


def _copy_rows(
    connection: pymysql.connections.Connection,
    guarded_sql: str,
    *,
    local: duckdb.DuckDBPyConnection,
    columns: tuple[Column, ...],
    insert: str,
    deadline: float,
) -> int:
    """Copy guarded rows and return the byte count used by the result-size limits.

    The caller owns both connections. This helper closes its source cursor
    before writing the final partial batch. The returned count follows the
    result-size accounting policy; it does not measure DuckDB memory or disk use.
    """
    batch: list[tuple[object, ...]] = []
    size = 0
    count = 0
    with connection.cursor(SSCursor) as cursor:
        cursor.execute(guarded_sql)
        while row := cursor.fetchone():
            if monotonic() >= deadline:
                raise DatabaseQueryInterruptedError("StarRocks read exceeded its deadline")
            if row[-1] == _CELL_LIMIT_FLAG:
                raise SqlSnapshotTooLargeError(CELL_LIMIT_MESSAGE)
            if row[-1] == _ROW_LIMIT_FLAG:
                raise SqlSnapshotTooLargeError(ROW_LIMIT_MESSAGE)
            if count >= MAX_ROWS:
                raise SqlSnapshotTooLargeError(row_limit_message(MAX_ROWS))
            values = tuple(_snapshot_value(value, column) for value, column in zip(row[:-1], columns, strict=True))
            cell_sizes = tuple(_cell_bytes(value) for value in values)
            row_bytes = sum(cell_sizes)
            if any(cell_size > MAX_CELL_BYTES for cell_size in cell_sizes):
                raise SqlSnapshotTooLargeError(CELL_LIMIT_MESSAGE)
            if row_bytes > MAX_ROW_BYTES:
                raise SqlSnapshotTooLargeError(ROW_LIMIT_MESSAGE)
            size += row_bytes
            if size > MAX_RESULT_BYTES:
                raise SqlSnapshotTooLargeError(RESULT_LIMIT_MESSAGE)
            count += 1
            batch.append((count, *values))
            if len(batch) >= _INSERT_BATCH_ROWS:
                local.executemany(insert, batch)
                batch.clear()
                if monotonic() >= deadline:
                    raise DatabaseQueryInterruptedError("StarRocks read exceeded its deadline")
    if batch:
        local.executemany(insert, batch)
    if monotonic() >= deadline:
        raise DatabaseQueryInterruptedError("StarRocks read exceeded its deadline")
    return size


def _guarded_query(sql: str, names: tuple[str, ...], marker: str) -> str:
    order = _outer_order(sql, names)
    sizes = [f"COALESCE(LENGTH(CAST(q.{starrocks_identifier(name)} AS STRING)), 0)" for name in names]
    cell_ok = " AND ".join(f"{size} <= {MAX_CELL_BYTES}" for size in sizes)
    row_ok = f"({' + '.join(sizes)}) <= {MAX_ROW_BYTES}"
    flag = f"CASE WHEN NOT ({cell_ok}) THEN {_CELL_LIMIT_FLAG} WHEN NOT ({row_ok}) THEN {_ROW_LIMIT_FLAG} ELSE 0 END"
    projected = ", ".join(
        f"CASE WHEN guarded.{starrocks_identifier(marker)} = 0 THEN guarded.{starrocks_identifier(name)} "
        f"ELSE NULL END AS {starrocks_identifier(name)}"
        for name in names
    )
    return (
        f"SELECT {projected}, guarded.{starrocks_identifier(marker)} FROM "
        f"(SELECT q.*, {flag} AS {starrocks_identifier(marker)} FROM ({sql}) AS q) AS guarded "
        f"{order} "
        f"LIMIT {MAX_ROWS + 1}"
    )


def _outer_order(sql: str, names: tuple[str, ...]) -> str:
    statement = sqlglot.parse_one(sql, read="starrocks")
    order = statement.args.get("order")
    if not isinstance(order, exp.Order):
        return ""
    outputs = {name.casefold(): name for name in names}
    terms: list[str] = []
    for ordered in order.expressions:
        if not isinstance(ordered, exp.Ordered):
            raise InvalidSqlError("ORDER BY must use output columns")
        expression = ordered.this
        if isinstance(expression, exp.Column) and expression.name.casefold() in outputs:
            key = f"guarded.{starrocks_identifier(outputs[expression.name.casefold()])}"
        elif isinstance(expression, exp.Literal) and expression.is_int and 1 <= int(expression.this) <= len(names):
            key = f"guarded.{starrocks_identifier(names[int(expression.this) - 1])}"
        else:
            raise InvalidSqlError("ORDER BY must use output columns")
        direction = "DESC" if ordered.args.get("desc") else "ASC"
        nulls_first = ordered.args.get("nulls_first")
        nulls = "" if nulls_first is None else " NULLS FIRST" if nulls_first else " NULLS LAST"
        terms.append(f"{key} {direction}{nulls}")
    return "ORDER BY " + ", ".join(terms)


def _column_type(item: Sequence[object]) -> str:
    type_code = item[1]
    if type_code in {FIELD_TYPE.TINY, FIELD_TYPE.SHORT, FIELD_TYPE.LONG, FIELD_TYPE.INT24, FIELD_TYPE.YEAR}:
        return "BIGINT"
    if type_code == FIELD_TYPE.LONGLONG:
        return "HUGEINT"
    if type_code == FIELD_TYPE.FLOAT:
        return "FLOAT"
    if type_code == FIELD_TYPE.DOUBLE:
        return "DOUBLE"
    if type_code in {FIELD_TYPE.DECIMAL, FIELD_TYPE.NEWDECIMAL}:
        width, scale = item[4], item[5]
        # StarRocks 4.0 reports DECIMAL display width, including three or four extra characters.
        precision = width - (4 if scale else 3) if isinstance(width, int) and isinstance(scale, int) else None
        if isinstance(precision, int) and isinstance(scale, int) and 1 <= precision <= 38 and 0 <= scale <= precision:
            return f"DECIMAL({precision},{scale})"
        return "VARCHAR"
    if type_code == FIELD_TYPE.DATE:
        return "DATE"
    if type_code in {FIELD_TYPE.DATETIME, FIELD_TYPE.TIMESTAMP}:
        return "TIMESTAMP"
    if type_code in {FIELD_TYPE.BLOB, FIELD_TYPE.TINY_BLOB, FIELD_TYPE.MEDIUM_BLOB, FIELD_TYPE.LONG_BLOB}:
        return "BLOB"
    if type_code == FIELD_TYPE.JSON:
        return "JSON"
    return "VARCHAR"


def _snapshot_value(value: object, column: Column) -> object:
    if value is None:
        return None
    if column.data_type == "BLOB":
        return bytes(value) if isinstance(value, (bytes, bytearray, memoryview)) else str(value).encode("utf-8")
    if column.data_type == "JSON":
        return value if isinstance(value, str) else json.dumps(value, ensure_ascii=False, default=str)
    if column.data_type == "VARCHAR" and not isinstance(value, str):
        return str(value)
    return value


def _cell_bytes(value: object) -> int:
    if value is None:
        return 1
    if isinstance(value, bytes):
        return len(value)
    return len(str(value).encode("utf-8"))
