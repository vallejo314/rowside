"""Parse and format one-based worksheet coordinates independently of ZIP handling."""

import re

from pydantic import ValidationError

from rowside.domain.workbook import CellRectangle, WorkbookError

_RANGE = re.compile(r"\$?([A-Za-z]{1,3})\$?([1-9][0-9]{0,6})(?::\$?([A-Za-z]{1,3})\$?([1-9][0-9]{0,6}))?")


def parse_rectangle(reference: str) -> CellRectangle:
    """Parse an A1 address or rectangle without accepting sheet names."""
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
    """Format a canonical rectangle for messages and dataset labels."""
    first = f"{column_letters(rectangle.left)}{rectangle.top}"
    last = f"{column_letters(rectangle.right)}{rectangle.bottom}"
    return first if first == last else f"{first}:{last}"


def column_letters(column: int) -> str:
    """Format a one-based column number as Excel letters."""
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
