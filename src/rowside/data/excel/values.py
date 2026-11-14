"""Preserve saved cell values while determining SQL column types."""

import json
import math
from datetime import date, datetime, time, timedelta
from typing import Literal

from openpyxl.styles.numbers import is_datetime

from rowside.domain.workbook import WorkbookError

type ExcelValue = str | int | float | bool | date | datetime | time | timedelta | None
type ExcelSqlType = Literal["VARCHAR", "BOOLEAN", "BIGINT", "DOUBLE", "DATE", "TIMESTAMP", "TIME", "INTERVAL"]

_MAX_PREVIEW_TEXT_BYTES = 512
_MAX_HEADER_BYTES = 1024


def normalize_value(value: object, number_format: str, *, date_epoch: datetime | None = None) -> ExcelValue:
    """Preserve time components and normalize date-only cells.

    Args:
        value: The workbook reader's scalar value, with original text restored.
        number_format: The source cell's Excel number format.
        date_epoch: Workbook epoch for numeric serials in ``[0, 1)`` only.
            Leave unset when the cell's numeric provenance is unknown or the
            value came from explicit ISO time text; otherwise a date format
            could invent a date.
    """
    if isinstance(value, time) and date_epoch is not None and is_datetime(number_format) in ("date", "datetime"):
        value = datetime.combine(date_epoch.date(), value)
    if isinstance(value, datetime):
        if value.time() == time() and is_datetime(number_format) == "date":
            return value.date()
        return value
    if isinstance(value, float) and not math.isfinite(value):
        raise WorkbookError("cell_error", "Selected cells contain a non-finite number")
    if value is None or isinstance(value, (str, int, float, bool, date, time, timedelta)):
        return value
    raise WorkbookError("cell_error", "Selected cells contain an unsupported value")


def value_type(value: ExcelValue) -> ExcelSqlType | None:
    """Describe a nonblank scalar without converting text identifiers."""
    if value is None:
        return None
    if isinstance(value, bool):
        return "BOOLEAN"
    if isinstance(value, int):
        return "BIGINT" if -(2**63) <= value < 2**63 else "VARCHAR"
    if isinstance(value, float):
        return "DOUBLE"
    if isinstance(value, datetime):
        return "TIMESTAMP"
    if isinstance(value, date):
        return "DATE"
    if isinstance(value, time):
        return "TIME"
    if isinstance(value, timedelta):
        return "INTERVAL"
    return "VARCHAR"


def combined_type(current: ExcelSqlType | None, incoming: ExcelSqlType | None) -> ExcelSqlType | None:
    """Widen numeric and date families; preserve other mixtures as text."""
    if current is None:
        return incoming
    if incoming is None or current == incoming:
        return current
    if {current, incoming} <= {"BIGINT", "DOUBLE"}:
        return "DOUBLE"
    if {current, incoming} <= {"DATE", "TIMESTAMP"}:
        return "TIMESTAMP"
    return "VARCHAR"


def text_value(value: ExcelValue) -> str | None:
    """Use a stable text representation for mixed columns and source previews."""
    if value is None:
        return None
    if isinstance(value, bool):
        return "true" if value else "false"
    if isinstance(value, (datetime, date, time)):
        return value.isoformat()
    return str(value)


def typed_value(value: ExcelValue, sql_type: ExcelSqlType) -> ExcelValue:
    """Apply only conversions selected by the full-column classifier."""
    if sql_type == "VARCHAR":
        return text_value(value)
    if sql_type == "TIMESTAMP" and isinstance(value, date) and not isinstance(value, datetime):
        return datetime.combine(value, time())
    return value


def preview_text(value: str) -> tuple[str, bool]:
    """Bound serialized cell text, including JSON escaping of control characters."""
    candidate = value[:_MAX_PREVIEW_TEXT_BYTES]
    if len(json.dumps(candidate, ensure_ascii=False).encode("utf-8")) <= _MAX_PREVIEW_TEXT_BYTES:
        return candidate, len(candidate) < len(value)
    low, high = 0, len(candidate)
    while low < high:
        middle = (low + high + 1) // 2
        if len(json.dumps(candidate[:middle], ensure_ascii=False).encode("utf-8")) <= _MAX_PREVIEW_TEXT_BYTES:
            low = middle
        else:
            high = middle - 1
    return candidate[:low], True


def unique_headers(values: tuple[ExcelValue, ...]) -> tuple[tuple[str, ...], tuple[str, ...]]:
    """Choose distinct column names and report renamed headers."""
    used: set[str] = set()
    names: list[str] = []
    notices: list[str] = []
    for index, value in enumerate(values, 1):
        original = text_value(value) or ""
        if len(original.encode("utf-8")) > _MAX_HEADER_BYTES or "\x00" in original:
            raise WorkbookError("limit", "Selected column headers exceed the supported length")
        base = original.strip() or f"column_{index}"
        name = base
        suffix = 2
        while name.casefold() in used:
            name = f"{base}_{suffix}"
            suffix += 1
        used.add(name.casefold())
        names.append(name)
        if name != original:
            notices.append(f"Column {index} uses the SQL name {name!r}.")
    return tuple(names), tuple(notices)
