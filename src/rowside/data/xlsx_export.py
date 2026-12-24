"""Native Excel table writer (`write_xlsx`) for bounded query exports.

Builds a single-sheet `Results` workbook (`QueryResults` native Excel table,
frozen header row, banded rows) with `XlsxWriter` using disk-backed XML scratch
files and a byte-capped ZIP writer so large exports fail cleanly within worker
limits.
"""

import math
import re
import sys
from collections.abc import Iterable
from contextlib import ExitStack, suppress
from datetime import date, datetime, time
from decimal import Decimal
from io import StringIO
from pathlib import Path
from tempfile import TemporaryDirectory
from typing import BinaryIO, TextIO, cast

from xlsxwriter import Workbook
from xlsxwriter.exceptions import FileCreateError
from xlsxwriter.format import Format
from xlsxwriter.packager import Packager
from xlsxwriter.worksheet import Worksheet

from rowside.domain.excel_export import (
    MAX_EXCEL_CELL_CHARACTERS,
    MAX_EXCEL_CELLS,
    MAX_EXCEL_COLUMNS,
    MAX_EXCEL_CONTENT_BYTES,
    MAX_EXCEL_HEADER_CHARACTERS,
    MAX_EXCEL_ROWS,
    ExcelExportError,
    ExcelExportReason,
)
from rowside.domain.schema import Column


class _BoundedFile:
    def __init__(self, output: BinaryIO, max_bytes: int) -> None:
        self._output = output
        self._max_bytes = max_bytes
        self._aborted = False

    def abort(self) -> None:
        # ZipFile may finish in __del__ after XlsxWriter raises. Discard that output.
        self._aborted = True

    def write(self, data: bytes) -> int:
        if self._aborted:
            return len(data)
        if self.tell() + len(data) > self._max_bytes:
            raise ExcelExportError(ExcelExportReason.RESOURCES)
        return self._output.write(data)

    def seek(self, offset: int, whence: int = 0) -> int:
        if self._aborted:
            return 0
        return self._output.seek(offset, whence)

    def tell(self) -> int:
        if self._aborted:
            return 0
        return self._output.tell()

    def flush(self) -> None:
        if not self._aborted:
            self._output.flush()


class _XmlFile(StringIO):
    """Provide XlsxWriter's StringIO interface without buffering XML in memory."""

    def __init__(self, output: TextIO) -> None:
        super().__init__()
        self._output = output

    def write(self, text: str) -> int:
        return self._output.write(text)

    def flush(self) -> None:
        self._output.flush()

    def close(self) -> None:
        try:
            self._output.close()
        finally:
            super().close()


class _Packager(Packager):  # type: ignore[misc]
    def __init__(self) -> None:
        super().__init__()
        self._xml_files = ExitStack()

    def _create_package(self) -> list[tuple[str, str, bool]]:
        with self._xml_files:
            return cast(list[tuple[str, str, bool]], super()._create_package())

    def _filename(self, xml_filename: str) -> StringIO:
        filename = cast(str, super()._filename(xml_filename))
        output = self._xml_files.enter_context(open(filename, "w", encoding="utf-8"))
        # XlsxWriter accepts caller-owned XML streams only as StringIO instances.
        # Its ZIP source list retains the disk path registered by the base method.
        return self._xml_files.enter_context(_XmlFile(output))


class _Workbook(Workbook):  # type: ignore[misc]
    def _get_packager(self) -> _Packager:
        return _Packager()


def write_xlsx(
    columns: tuple[Column, ...],
    rows: Iterable[tuple[object, ...]],
    *,
    output_path: Path,
    max_bytes: int,
    temp_directory: Path | None = None,
) -> bytes:
    """Build an `.xlsx` table workbook and remove all ZIP and XML scratch files.

    Empty results include one blank table row because Excel tables require at
    least one data row. `None` writes blank cells. Native Excel cells are used
    for booleans, ints (`abs(v) < 10**15`), floats that stay finite and
    non-subnormal (or zero) at 16 significant digits, finite decimals up to 15
    significant digits that fit that float range without underflowing to zero,
    and naive 1900+ millisecond-precision dates/times/timestamps in `DATE`,
    `TIME`, `TIMESTAMP`, `TIMESTAMP_S`, or `TIMESTAMP_MS` columns (including
    matching ISO strings). All other values stay literal text.

    Disables `XlsxWriter` string conversion to formulas, URLs, or numbers.
    Maps `OSError`, `FileCreateError`, and `MemoryError` to
    `ExcelExportError(ExcelExportReason.RESOURCES)`, and always unlinks
    `output_path` in `finally`.

    Args:
        columns: Ordered result headers and original DuckDB types.
        rows: Result rows, consumed once within the workbook budgets.
        output_path: Scratch ZIP path, removed before returning or raising.
        max_bytes: Maximum ZIP size, enforced before each file write.
        temp_directory: Parent for a private directory containing XML scratch.

    Returns:
        Complete `.xlsx` file bytes.

    Raises:
        ExcelExportError: If the result exceeds an Excel limit, contains
            disallowed header/encoding characters, or hits a resource limit.
    """
    closing = False
    try:
        content_bytes = _validate_columns(columns)
        if max_bytes < 1:
            raise ExcelExportError(ExcelExportReason.RESOURCES)
        with TemporaryDirectory(prefix="xlsx-", dir=temp_directory) as private_directory:
            with output_path.open("w+b") as output:
                bounded = _BoundedFile(output, max_bytes)
                workbook = _Workbook(
                    bounded,
                    {
                        "tmpdir": private_directory,
                        "strings_to_formulas": False,
                        "strings_to_urls": False,
                        "strings_to_numbers": False,
                    },
                )
                try:
                    worksheet = workbook.add_worksheet("Results")
                    formats = {
                        "date": workbook.add_format({"num_format": "yyyy-mm-dd"}),
                        "datetime": workbook.add_format({"num_format": "yyyy-mm-dd hh:mm:ss.000"}),
                        "time": workbook.add_format({"num_format": "hh:mm:ss.000"}),
                        "integer": workbook.add_format({"num_format": "0"}),
                        "text": workbook.add_format({"num_format": "@"}),
                        "blank": workbook.add_format(),
                    }
                    worksheet.freeze_panes(1, 0)
                    for index, column in enumerate(columns):
                        column_format = _column_format(column, workbook, formats)
                        _check_write(worksheet.set_column(index, index, _column_width(column), column_format))
                    row_number = 0
                    for row_number, row in enumerate(rows, start=1):
                        if row_number >= MAX_EXCEL_ROWS:
                            raise ExcelExportError(ExcelExportReason.DIMENSIONS)
                        if (row_number + 1) * len(columns) > MAX_EXCEL_CELLS:
                            raise ExcelExportError(ExcelExportReason.CELL_COUNT)
                        if len(row) != len(columns):
                            raise ExcelExportError(ExcelExportReason.DIMENSIONS)
                        for column_number, (column, value) in enumerate(zip(columns, row, strict=True)):
                            text = _value_text(value)
                            content_bytes += _validate_text(text)
                            if content_bytes > MAX_EXCEL_CONTENT_BYTES:
                                raise ExcelExportError(ExcelExportReason.CONTENT_SIZE)
                            _write_cell(worksheet, row_number, column_number, value, column, formats)
                    _check_write(
                        worksheet.add_table(
                            0,
                            0,
                            max(1, row_number),
                            len(columns) - 1,
                            {
                                "name": "QueryResults",
                                "style": "Table Style Medium 2",
                                "banded_rows": True,
                                "columns": [{"header": _table_header(column.name)} for column in columns],
                            },
                        )
                    )
                    for index, column in enumerate(columns):
                        _check_write(worksheet.write_string(0, index, column.name))
                    closing = True
                    workbook.close()
                except BaseException:
                    if not closing:
                        with suppress(Exception):
                            workbook.close()
                    bounded.abort()
                    raise
                output.seek(0)
                return output.read()
    except (OSError, FileCreateError, MemoryError) as error:
        raise ExcelExportError(ExcelExportReason.RESOURCES) from error
    finally:
        with suppress(OSError):
            output_path.unlink(missing_ok=True)


def _validate_columns(columns: tuple[Column, ...]) -> int:
    if not columns or len(columns) > MAX_EXCEL_COLUMNS:
        raise ExcelExportError(ExcelExportReason.DIMENSIONS)
    names: set[str] = set()
    content_bytes = 0
    for column in columns:
        content_bytes += _validate_text(column.name, header=True)
        name = column.name.casefold()
        if not name or name in names:
            raise ExcelExportError(ExcelExportReason.HEADER)
        names.add(name)
    if content_bytes > MAX_EXCEL_CONTENT_BYTES:
        raise ExcelExportError(ExcelExportReason.CONTENT_SIZE)
    return content_bytes


def _validate_text(text: str, *, header: bool = False) -> int:
    if header and re.search(r"[\x00-\x1f\ufffe\uffff]", text):
        raise ExcelExportError(ExcelExportReason.CHARACTERS)
    try:
        units = len(text.encode("utf-16-le")) // 2
        size = len(text.encode("utf-8"))
    except UnicodeEncodeError as error:
        raise ExcelExportError(ExcelExportReason.CHARACTERS) from error
    limit = MAX_EXCEL_HEADER_CHARACTERS if header else MAX_EXCEL_CELL_CHARACTERS
    if units > limit:
        raise ExcelExportError(ExcelExportReason.HEADER if header else ExcelExportReason.CELL_LENGTH)
    return size


def _value_text(value: object) -> str:
    if value is None:
        return ""
    if isinstance(value, (datetime, date, time)):
        return value.isoformat()
    return str(value)


def _table_header(name: str) -> str:
    # Table attributes bypass XlsxWriter's escaping of literal Excel escapes.
    return re.sub(r"(_x[0-9a-fA-F]{4}_)", r"_x005F\1", name)


def _write_cell(
    worksheet: Worksheet,
    row: int,
    column_number: int,
    value: object,
    column: Column,
    formats: dict[str, Format],
) -> None:
    if value is None:
        result = worksheet.write_blank(row, column_number, None, formats["blank"])
    elif isinstance(value, bool):
        result = worksheet.write_boolean(row, column_number, value)
    elif isinstance(value, int) and abs(value) < 10**15:
        result = worksheet.write_number(row, column_number, value, formats["integer"])
    elif isinstance(value, float) and _native_float(value):
        result = worksheet.write_number(row, column_number, value)
    elif isinstance(value, Decimal) and _native_decimal(value):
        result = worksheet.write_number(row, column_number, value, formats.get(f"decimal:{column.data_type}"))
    else:
        temporal = _native_temporal(value, column.data_type)
        if temporal is not None:
            kind = "datetime" if isinstance(temporal, datetime) else "time" if isinstance(temporal, time) else "date"
            if isinstance(temporal, datetime) and temporal.date() == date(1900, 1, 1):
                # XlsxWriter treats this date as a time-only datetime; retain its day.
                fraction = (temporal - datetime(1900, 1, 1)).total_seconds() / 86_400
                result = worksheet.write_number(row, column_number, 1 + fraction, formats[kind])
            else:
                result = worksheet.write_datetime(row, column_number, temporal, formats[kind])
        else:
            result = worksheet.write_string(row, column_number, _value_text(value), formats["text"])
    _check_write(result)


def _native_float(value: float) -> bool:
    # XlsxWriter serializes numbers with 16 significant digits. Check that range
    # because Excel cannot preserve subnormal values or numbers rounded to infinity.
    serialized = float(format(value, ".16g"))
    return math.isfinite(serialized) and (value == 0 or abs(serialized) >= sys.float_info.min)


def _native_decimal(value: Decimal) -> bool:
    if not value.is_finite():
        return False
    digits = value.as_tuple().digits
    end = len(digits)
    while end > 0 and digits[end - 1] == 0:
        end -= 1
    converted = float(value)
    return end <= 15 and _native_float(converted) and (converted != 0 or value.is_zero())


def _native_temporal(value: object, data_type: str) -> date | datetime | time | None:
    if data_type not in {"DATE", "TIME", "TIMESTAMP", "TIMESTAMP_S", "TIMESTAMP_MS"}:
        return None
    parsed: object = value
    if isinstance(value, str):
        patterns = {
            "DATE": r"\d{4}-\d{2}-\d{2}",
            "TIME": r"\d{2}:\d{2}:\d{2}(?:\.\d{1,6})?",
        }
        pattern = patterns.get(data_type, r"\d{4}-\d{2}-\d{2}[ T]\d{2}:\d{2}:\d{2}(?:\.\d{1,6})?")
        if re.fullmatch(pattern, value) is None:
            return None
        try:
            if data_type == "DATE":
                parsed = date.fromisoformat(value)
            elif data_type == "TIME":
                parsed = time.fromisoformat(value)
            else:
                parsed = datetime.fromisoformat(value)
        except ValueError:
            return None
    if isinstance(parsed, (datetime, time)):
        if parsed.tzinfo is not None or parsed.microsecond % 1000:
            return None
    if isinstance(parsed, date) and parsed.year < 1900:
        return None
    return parsed if isinstance(parsed, (date, datetime, time)) else None


def _column_width(column: Column) -> int:
    if column.data_type.startswith("TIMESTAMP"):
        return 25
    if column.data_type in {"DATE", "TIME"}:
        return 14
    if column.data_type == "BOOLEAN":
        return 12
    return min(32, max(16, len(column.name) + 2))


def _column_format(column: Column, workbook: Workbook, formats: dict[str, Format]) -> Format | None:
    data_type = column.data_type
    decimal = re.fullmatch(r"DECIMAL\(\d+,\s*(\d+)\)", data_type)
    if decimal:
        key = f"decimal:{data_type}"
        if key not in formats:
            scale = int(decimal[1])
            scale_key = f"scale:{scale}"
            if scale_key not in formats:
                number_format = "0" if scale == 0 else "0." + "0" * scale
                formats[scale_key] = workbook.add_format({"num_format": number_format})
            formats[key] = formats[scale_key]
        return formats[key]
    if data_type in {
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
    }:
        return formats["integer"]
    if data_type in {"FLOAT", "DOUBLE", "BOOLEAN"}:
        return None
    if data_type == "DATE":
        return formats["date"]
    if data_type == "TIME":
        return formats["time"]
    if data_type in {"TIMESTAMP", "TIMESTAMP_S", "TIMESTAMP_MS"}:
        return formats["datetime"]
    return formats["text"]


def _check_write(result: int) -> None:
    if result != 0:
        raise ExcelExportError(ExcelExportReason.CHARACTERS)
