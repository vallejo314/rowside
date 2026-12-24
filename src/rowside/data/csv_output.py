"""Bounded, spreadsheet-safe CSV export writer (`write_csv`).

Quotes every field (`csv.QUOTE_ALL`), prefixes formula-like strings (including
fullwidth `=`, `+`, `-`, `@` after leading whitespace, BOM, or NUL) with a tab,
and fails with `RowBlockTooLargeError` before exceeding `max_bytes`.
"""

import csv
from collections.abc import Iterable

from rowside.domain.query_errors import RowBlockTooLargeError
from rowside.domain.schema import Column

_FORMULA_PREFIXES = ("=", "+", "-", "@", "＝", "＋", "－", "＠")
_IGNORED_FORMULA_LEADING = " \t\r\n\v\f\u00a0\ufeff\x00"


class _BoundedCsv:
    """Collect CSV chunks up to the UTF-8 byte limit."""

    def __init__(self, max_bytes: int) -> None:
        self._parts: list[str] = []
        self._size = 0
        self._max_bytes = max_bytes

    def write(self, value: str) -> int:
        """Add a CSV chunk, raising an error if it exceeds the byte limit."""
        size = len(value.encode("utf-8"))
        if self._size + size > self._max_bytes:
            raise RowBlockTooLargeError("CSV export exceeds the configured size limit")
        self._parts.append(value)
        self._size += size
        return len(value)

    def content(self) -> str:
        """Join the CSV chunks after the query finishes."""
        return "".join(self._parts)


def write_csv(columns: tuple[Column, ...], rows: Iterable[tuple[object, ...]], *, max_bytes: int) -> bytes:
    """Serialize rows once, escaping formula-like text and enforcing a UTF-8 budget.

    The header is written before consuming rows. Cell text is not truncated;
    exceeding the byte limit raises instead of returning partial output.

    Args:
        columns: Ordered result headers.
        rows: Result rows consumed once after the header fits.
        max_bytes: Maximum UTF-8 size, including CSV quoting and line endings.

    Returns:
        The complete UTF-8 CSV file.

    Raises:
        RowBlockTooLargeError: If serialized output exceeds the byte limit.
    """
    output = _BoundedCsv(max_bytes)
    writer = csv.writer(output, quoting=csv.QUOTE_ALL)
    writer.writerow(_spreadsheet_safe_csv_field(column.name) for column in columns)
    writer.writerows(tuple(_spreadsheet_safe_csv_field(value) for value in row) for row in rows)
    return output.content().encode("utf-8")


def _spreadsheet_safe_csv_field(value: object) -> object:
    """Keep text that looks like a formula from executing in spreadsheets."""
    if not isinstance(value, str):
        return value
    if value.lstrip(_IGNORED_FORMULA_LEADING).startswith(_FORMULA_PREFIXES):
        return "\t" + value
    return value
