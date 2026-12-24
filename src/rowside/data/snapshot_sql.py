"""Filtered, deterministically ordered snapshot SQL builder (`ordered_snapshot_query`).

Translates active grid sorts and string filters into a parameterized DuckDB
`SELECT` over a materialized `SqlSnapshot` table aliased as `result`.
"""

from rowside.data.sql_identifiers import column_sql, quoted_identifier
from rowside.data.sql_snapshot import SqlSnapshot
from rowside.data.string_filter_sql import InvalidColumnError, string_filter_sql
from rowside.domain.query_errors import InvalidSqlError
from rowside.domain.row_request import SortKey
from rowside.domain.string_filter import StringFilter


def ordered_snapshot_query(
    sorts: tuple[SortKey, ...],
    filters: dict[str, StringFilter],
    snapshot: SqlSnapshot,
    projection: str,
) -> tuple[str, list[object]]:
    """Build a parameterized `SELECT` over `snapshot` with grid filters and stable ordering.

    Validates sort and filter columns against `snapshot.columns`, applies each
    sort with `NULLS LAST`, and appends `snapshot.order_column ASC` as a final
    tie-breaker so ties keep the query's original row order.

    `projection` is interpolated directly after `SELECT`; callers must build it
    from trusted snapshot columns referencing the `result` table alias. Returns
    `(query_sql, parameters)` with all filter values bound positionally.

    Raises:
        InvalidSqlError: If any sort or filter column is missing from `snapshot`
            or a filtered column is not `VARCHAR`.
    """
    names = {column.name for column in snapshot.columns}
    if any(sort.column not in names for sort in sorts):
        raise InvalidSqlError("Unknown query result sort column")
    try:
        predicate, parameters = string_filter_sql(
            filters, {column.name: column.data_type for column in snapshot.columns}, alias="result"
        )
    except InvalidColumnError as error:
        raise InvalidSqlError(str(error)) from error
    order_clauses = [f"{column_sql(sort.column, alias='result')} {sort.direction.upper()} NULLS LAST" for sort in sorts]
    order_clauses.append(f"{column_sql(snapshot.order_column, alias='result')} ASC")
    order_sql = ", ".join(order_clauses)
    return (
        f"SELECT {projection} FROM {quoted_identifier(snapshot.table_name)} AS result "
        f"WHERE {predicate} ORDER BY {order_sql}",
        list(parameters),
    )
