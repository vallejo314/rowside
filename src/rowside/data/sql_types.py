"""Recognize complete DuckDB scalar types before crossing the Python boundary."""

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
    """Match scalar numbers, excluding lists and fixed arrays of those numbers."""
    return data_type in _NUMBER_TYPES or _DECIMAL_TYPE.fullmatch(data_type) is not None
