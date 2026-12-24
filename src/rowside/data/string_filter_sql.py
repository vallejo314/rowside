"""DuckDB `WHERE`-clause compiler for validated grid string filters (`string_filter_sql`, `InvalidColumnError`).

Compiles `TextFilter` and `ValuesFilter` models into parameterized DuckDB
predicates over `VARCHAR` result columns.
"""

from rowside.data.sql_identifiers import column_sql
from rowside.domain.string_filter import StringFilter, TextFilter


class InvalidColumnError(ValueError):
    """Raised when a filter references an unknown or non-`VARCHAR` column."""


def string_filter_sql(
    filters: dict[str, StringFilter], column_types: dict[str, str], *, alias: str
) -> tuple[str, list[object]]:
    """Compile active string filters into a DuckDB `WHERE` predicate and bound parameters.

    Each column in `filters` must appear in `column_types` (the unformatted
    result schema) with type `VARCHAR`. `alias` is inserted unquoted and must
    be a trusted internal SQL alias.

    `TextFilter` compiles to case-insensitive `contains` or equality using
    `lower(...)` (excluding `NULL` rows). `ValuesFilter` compiles to exact
    `IN (?, ...)` matches, `IS NULL` when `None` is included (combined with `OR`
    if both are present), or `FALSE` when its selection is empty. Multiple
    column filters are joined with `AND`; an empty `filters` mapping returns
    `("TRUE", [])`.

    Raises:
        InvalidColumnError: If a filtered column is missing or not `VARCHAR`.
    """
    predicates: list[str] = []
    parameters: list[object] = []
    for column, model in filters.items():
        if column_types.get(column) != "VARCHAR":
            raise InvalidColumnError(f"Unknown or non-string filter column: {column}")
        expression = column_sql(column, alias=alias)
        if isinstance(model, TextFilter):
            predicate = (
                f"contains(lower({expression}), lower(?))"
                if model.operator == "contains"
                else f"lower({expression}) = lower(?)"
            )
            predicates.append(predicate)
            parameters.append(model.value)
            continue

        selected = [value for value in model.values if value is not None]
        choices: list[str] = []
        if selected:
            placeholders = ", ".join("?" for _ in selected)
            choices.append(f"{expression} IN ({placeholders})")
            parameters.extend(selected)
        if None in model.values:
            choices.append(f"{expression} IS NULL")
        predicates.append(f"({' OR '.join(choices)})" if choices else "FALSE")
    return " AND ".join(predicates) if predicates else "TRUE", parameters
