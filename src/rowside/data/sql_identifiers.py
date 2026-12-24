"""SQL identifier quoting helpers for DuckDB and StarRocks queries.

Provides `column_sql`, `quoted_identifier`, and `starrocks_identifier` to quote
single identifier names without altering their spelling.
"""


def column_sql(name: str, *, alias: str | None = "data") -> str:
    """Quote a schema-checked DuckDB column name, optionally prefixed by a table alias.

    `alias` is inserted unquoted and must be a trusted internal SQL alias (or
    `None` for an unqualified column). For example,
    `column_sql('a"b', alias="result")` returns `'result."a""b"'`.
    """
    prefix = f"{alias}." if alias is not None else ""
    return f"{prefix}{quoted_identifier(name)}"


def quoted_identifier(name: str) -> str:
    """Wrap one DuckDB identifier in double quotes, escaping embedded `"` as `""`."""
    escaped = name.replace('"', '""')
    return f'"{escaped}"'


def starrocks_identifier(name: str) -> str:
    """Wrap one StarRocks identifier in backticks, doubling any embedded backticks."""
    return "`" + name.replace("`", "``") + "`"
