"""PostgreSQL `SELECT` AST validator (`validate_pg_read`) using `postgast`.

Enforces the reader's read-only SQL policy before embedding user SQL inside the
server-side transfer guard in `pg_snapshot`.
"""

from typing import Any

import postgast

from rowside.domain.query_errors import InvalidSqlError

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


def validate_pg_read(sql: str) -> str:
    """Parse, validate, and deparse one read-only PostgreSQL `SELECT` statement.

    Requires exactly one top-level `SELECT` and rejects write-capable or
    locking clauses (`INTO`, `FOR UPDATE`/`SHARE`, or non-`SELECT` nested
    statements such as data-modifying CTEs). Also rejects references to
    `pg_catalog`, `information_schema`, or unqualified `pg_*` relations,
    function calls not in the safe allowlist (only unqualified or
    `pg_catalog`-qualified allowlisted calls are allowed), and `||`
    concatenation operators.

    Returns:
        Deparsed SQL without comments or a trailing semicolon, ready to embed
        as a subquery.

    Raises:
        InvalidSqlError: If PostgreSQL cannot parse `sql` or the query
            violates the read policy.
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


def _safe_function(node: Any) -> bool:
    names = [part.string.sval for part in node.funcname]
    if len(names) == 1:
        return names[0] in _SAFE_FUNCTIONS
    return len(names) == 2 and names[0] == "pg_catalog" and names[1] in _SAFE_FUNCTIONS
