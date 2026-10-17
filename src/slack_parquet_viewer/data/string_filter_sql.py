"""Compile validated string filters into bound DuckDB predicates."""

from slack_parquet_viewer.data.sql_identifiers import column_sql
from slack_parquet_viewer.domain.string_filter import StringFilter, TextFilter


class InvalidColumnError(ValueError):
    """Report a requested column absent from or incompatible with a result."""


def string_filter_sql(
    filters: dict[str, StringFilter], column_types: dict[str, str], *, alias: str
) -> tuple[str, list[object]]:
    """Build predicates from result columns while binding every filter value.

    Args:
        filters: Active text or selected-value filters keyed by column name.
        column_types: Types from the unformatted result schema.
        alias: SQL alias for the result whose columns are filtered.

    Returns:
        The combined predicate and its positional parameter values.

    Raises:
        InvalidColumnError: If a filter column is absent or not a string.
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
