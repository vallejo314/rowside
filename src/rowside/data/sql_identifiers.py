"""Quote individual identifiers for DuckDB and StarRocks queries."""


def column_sql(name: str, *, alias: str | None = "data") -> str:
    """Quote a column name that has already been checked against the schema."""
    prefix = f"{alias}." if alias is not None else ""
    return f"{prefix}{quoted_identifier(name)}"


def quoted_identifier(name: str) -> str:
    """Escape one DuckDB identifier without changing its spelling."""
    escaped = name.replace('"', '""')
    return f'"{escaped}"'


def starrocks_identifier(name: str) -> str:
    """Escape one StarRocks identifier without changing its spelling."""
    return "`" + name.replace("`", "``") + "`"
