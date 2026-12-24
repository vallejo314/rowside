"""One-based Excel A1 coordinate parser and formatter.

Defines `parse_rectangle`, `range_address`, and `column_letters` independently
of ZIP or `openpyxl` handling.
"""

import re

from pydantic import ValidationError

from rowside.domain.workbook import CellRectangle, WorkbookError

_RANGE = re.compile(r"\$?([A-Za-z]{1,3})\$?([1-9][0-9]{0,6})(?::\$?([A-Za-z]{1,3})\$?([1-9][0-9]{0,6}))?")


def parse_rectangle(reference: str) -> CellRectangle:
    """Parse an A1 cell address or `A1:B2` rectangle into a `CellRectangle`.

    Allows optional `$` absolute anchors and rejects sheet prefixes,
    whitespace, reversed endpoints, or out-of-bounds coordinates with
    `WorkbookError("invalid_selection", ...)`.
    """
    match = _RANGE.fullmatch(reference)
    if match is None:
        raise WorkbookError("invalid_selection", "Enter a rectangle such as B4:G212")
    left, top, right, bottom = match.groups()
    try:
        return CellRectangle(
            top=int(top), left=_column_number(left), bottom=int(bottom or top), right=_column_number(right or left)
        )
    except ValidationError as error:
        raise WorkbookError(
            "invalid_selection", "Range is outside the worksheet or its endpoints are reversed"
        ) from error


def range_address(rectangle: CellRectangle) -> str:
    """Format `rectangle` as `A1` (single cell) or `A1:B2` (multi-cell range)."""
    first = f"{column_letters(rectangle.left)}{rectangle.top}"
    last = f"{column_letters(rectangle.right)}{rectangle.bottom}"
    return first if first == last else f"{first}:{last}"


def column_letters(column: int) -> str:
    """Convert a 1-based column number to uppercase Excel letters (`1 -> "A"`, `27 -> "AA"`)."""
    result = ""
    while column:
        column, remainder = divmod(column - 1, 26)
        result = chr(65 + remainder) + result
    return result


def _column_number(letters: str) -> int:
    result = 0
    for letter in letters.upper():
        result = result * 26 + ord(letter) - 64
    return result
