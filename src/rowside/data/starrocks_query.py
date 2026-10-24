"""Validate a StarRocks SELECT before sending it to the source."""

import sqlglot
from sqlglot import exp
from sqlglot.errors import ParseError

from rowside.domain.db_resource import STARROCKS_SYSTEM_DATABASES
from rowside.domain.query_errors import InvalidSqlError

_SAFE_FUNCTIONS = frozenset(
    {
        "abs",
        "avg",
        "case",
        "cast",
        "ceil",
        "ceiling",
        "coalesce",
        "count",
        "current_date",
        "current_time",
        "current_timestamp",
        "extract",
        "floor",
        "if",
        "ifnull",
        "length",
        "lower",
        "max",
        "min",
        "nullif",
        "round",
        "substring",
        "sum",
        "trim",
        "try_cast",
        "upper",
    }
)


def validate_starrocks_read(sql: str, database: str) -> str:
    """Allow one scoped SELECT; reject comments, hints, and unsafe functions.

    Raises:
        InvalidSqlError: If the statement falls outside the reader's SQL policy.
    """
    if database.casefold() in STARROCKS_SYSTEM_DATABASES:
        raise InvalidSqlError("System databases are unavailable in read queries")
    if _has_comment(sql):
        raise InvalidSqlError("SQL comments and hints are unavailable in read queries")
    try:
        statements = sqlglot.parse(sql, read="starrocks", error_level=sqlglot.ErrorLevel.RAISE)
    except (ParseError, ValueError) as error:
        raise InvalidSqlError("StarRocks could not parse this query") from error
    if len(statements) != 1 or not isinstance(statements[0], (exp.Select, exp.Union)):
        raise InvalidSqlError("Run one SELECT statement")
    statement = statements[0]
    assert statement is not None
    for node in statement.walk():
        if isinstance(node, (exp.DDL, exp.DML, exp.Command, exp.Into, exp.Lock, exp.SessionParameter)):
            raise InvalidSqlError("Query contains a write-capable or session clause")
        if isinstance(node, exp.Table):
            if not isinstance(node.this, exp.Identifier) or node.catalog not in {"", "default_catalog"}:
                raise InvalidSqlError("Query uses an unsupported table source")
            if node.db.casefold() in STARROCKS_SYSTEM_DATABASES or (node.db and node.db != database):
                raise InvalidSqlError("Query reads outside the configured database")
            if node.name.casefold() in STARROCKS_SYSTEM_DATABASES:
                raise InvalidSqlError("System relations are unavailable")
        if isinstance(node, exp.Func):
            name = node.name if isinstance(node, exp.Anonymous) else node.sql_name()
            if name.lower() not in _SAFE_FUNCTIONS:
                raise InvalidSqlError("Query calls a function outside the read allowlist")
    return sql.strip().removesuffix(";").rstrip()


def _has_comment(sql: str) -> bool:
    quote: str | None = None
    index = 0
    while index < len(sql):
        char = sql[index]
        following = sql[index + 1] if index + 1 < len(sql) else ""
        if quote is not None:
            if char == "\\":
                index += 2
                continue
            if char == quote:
                if following == quote:
                    index += 2
                    continue
                quote = None
        elif char in {"'", '"', "`"}:
            quote = char
        elif char == "#" or (char == "-" and following == "-") or (char == "/" and following == "*"):
            return True
        index += 1
    return False
