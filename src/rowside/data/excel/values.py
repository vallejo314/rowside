"""Excel scalar normalization, SQL type inference, preview clipping, and header naming.

Used by `OpenpyxlExcelReader` to convert cell values into DuckDB-compatible
scalars (`normalize_value`, `typed_value`), classify column types (`value_type`,
`combined_type`), bound preview strings (`preview_text`), and build unique SQL
column names (`unique_headers`).
"""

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
    """Normalize an Excel cell scalar, turning date-only datetimes into `date`.

    Raises `WorkbookError("cell_error", ...)` on non-finite floats or
    unsupported scalar types.

    Args:
        value: Scalar value from the workbook reader, with original text
            restored.
        number_format: Source cell's Excel number format.
        date_epoch: Workbook epoch for numeric serials in `[0, 1)` only. Leave
            unset when the cell's numeric provenance is unknown or the value
            came from explicit ISO time text; otherwise a date format could
            invent a date.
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
    """Infer the DuckDB SQL type for one scalar, or `None` for blanks.

    Integers outside signed 64-bit `BIGINT` range fall back to `"VARCHAR"`,
    and text identifiers are never parsed as numbers.
    """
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
    """Merge two inferred column types into their common SQL type.

    Widens `BIGINT` + `DOUBLE` to `DOUBLE` (callers separately guard integer
    precision loss) and `DATE` + `TIMESTAMP` to `TIMESTAMP`; any other mismatch
    falls back to `VARCHAR`.
    """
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
    """Format a scalar as stable text (`true`/`false` for booleans, ISO-8601 for dates and times), or `None`."""
    if value is None:
        return None
    if isinstance(value, bool):
        return "true" if value else "false"
    if isinstance(value, (datetime, date, time)):
        return value.isoformat()
    return str(value)


def typed_value(value: ExcelValue, sql_type: ExcelSqlType) -> ExcelValue:
    """Coerce `value` to `sql_type`, converting to text for `VARCHAR` or promoting `DATE` to midnight `TIMESTAMP`."""
    if sql_type == "VARCHAR":
        return text_value(value)
    if sql_type == "TIMESTAMP" and isinstance(value, date) and not isinstance(value, datetime):
        return datetime.combine(value, time())
    return value


def preview_text(value: str) -> tuple[str, bool]:
    """Clip `value` so its UTF-8 JSON encoding fits within 512 bytes, returning `(text, truncated)`."""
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
    """Build case-insensitively unique SQL column names and rename notices.

    Rejects raw headers over 1,024 UTF-8 bytes or containing NUL bytes
    (`WorkbookError("limit", ...)`). Blank headers become `column_<index>`, and
    collisions get `_2`, `_3`, ... suffixes.
    """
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
