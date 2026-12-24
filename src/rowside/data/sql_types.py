"""DuckDB scalar numeric type predicate (`is_numeric_type`).

Identifies exact DuckDB numeric type names before deciding whether cells can
cross the Python boundary uncast for grid display or export.
"""

import re

_NUMBER_TYPES = frozenset(
    {
        "TINYINT",
        "SMALLINT",
        "INTEGER",
        "BIGINT",
        "HUGEINT",
        "UTINYINT",
        "USMALLINT",
        "UINTEGER",
        "UBIGINT",
        "UHUGEINT",
        "FLOAT",
        "DOUBLE",
    }
)
_DECIMAL_TYPE = re.compile(r"DECIMAL\(\d+,\s*\d+\)")


def is_numeric_type(data_type: str) -> bool:
    """Return whether `data_type` is an exact uppercase DuckDB scalar numeric type.

    Matches signed and unsigned DuckDB integers (`TINYINT` through `HUGEINT` and
    `UTINYINT` through `UHUGEINT`), `FLOAT`, `DOUBLE`, and `DECIMAL(p, s)`.
    Excludes compound types such as `INTEGER[]` or fixed-size arrays.
    """
    return data_type in _NUMBER_TYPES or _DECIMAL_TYPE.fullmatch(data_type) is not None
