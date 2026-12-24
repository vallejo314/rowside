"""Inspect native workbook XML without a second spreadsheet dependency."""

import errno
import io
import math
import sys
from collections.abc import Iterable, Iterator
from contextlib import suppress
from datetime import UTC, date, datetime, time
from decimal import Decimal, localcontext
from pathlib import Path
from typing import TextIO
from xml.etree import ElementTree as ET
from zipfile import ZipFile

import pytest
from xlsxwriter import Workbook
from xlsxwriter.exceptions import FileCreateError
from xlsxwriter.xmlwriter import XMLwriter

from rowside.data import xlsx_export
from rowside.data.xlsx_export import write_xlsx
from rowside.domain.excel_export import ExcelExportError, ExcelExportReason
from rowside.domain.schema import Column

NS = {"s": "http://schemas.openxmlformats.org/spreadsheetml/2006/main"}


def test_native_table_structure_and_literal_headers(tmp_path: Path) -> None:
    columns = tuple(Column(name=name, data_type="VARCHAR") for name in ("=header", "https://header", "001"))
    content = _export(tmp_path, columns, [("=1+1", "https://example.test", "001")])
    with ZipFile(io.BytesIO(content)) as archive:
        workbook = ET.fromstring(archive.read("xl/workbook.xml"))
        workbook_sheet = workbook.find("s:sheets/s:sheet", NS)
        assert workbook_sheet is not None and workbook_sheet.get("name") == "Results"
        table = ET.fromstring(archive.read("xl/tables/table1.xml"))
        assert table.get("name") == "QueryResults"
        assert table.get("ref") == "A1:C2"
        autofilter = table.find("s:autoFilter", NS)
        assert autofilter is not None and autofilter.get("ref") == "A1:C2"
        style = table.find("s:tableStyleInfo", NS)
        assert style is not None and style.get("name") == "TableStyleMedium2" and style.get("showRowStripes") == "1"
        assert [item.get("name") for item in table.findall("s:tableColumns/s:tableColumn", NS)] == [
            "=header",
            "https://header",
            "001",
        ]
        sheet = ET.fromstring(archive.read("xl/worksheets/sheet1.xml"))
        pane = sheet.find("s:sheetViews/s:sheetView/s:pane", NS)
        assert pane is not None and pane.get("state") == "frozen" and pane.get("ySplit") == "1"
        assert sheet.find("s:tableParts/s:tablePart", NS) is not None
        relationships = archive.read("xl/worksheets/_rels/sheet1.xml.rels")
        assert b"../tables/table1.xml" in relationships
        assert sheet.findall(".//s:f", NS) == []
        assert sheet.findall(".//s:hyperlink", NS) == []
        assert all(cell.get("t") == "s" for cell in sheet.findall("s:sheetData/s:row/s:c", NS))


def test_literal_strings_empty_string_null_and_xml_escaping(tmp_path: Path) -> None:
    values = [
        "=1+1",
        "+10",
        "-10",
        "@A1",
        "#DIV/0!",
        "0007",
        "https://example.test",
        "",
        None,
        "_x0001_",
        "a\x01b\x00c",
        "雪😀",
        " leading ",
        "a\rb",
    ]
    content = _export(tmp_path, (Column(name="text", data_type="VARCHAR"),), [(value,) for value in values])
    cells, strings = _cells(content)
    for row, expected in enumerate(values, start=2):
        cell = cells[f"A{row}"]
        if expected is None:
            assert cell.get("t") is None and cell.find("s:v", NS) is None
        else:
            assert cell.get("t") == "s"
            actual = strings[int(_cell_value(cell))]
            if expected == "_x0001_":
                assert actual == "_x005F_x0001_"
            elif expected == "a\x01b\x00c":
                assert actual == "a_x0001_b_x0000_c"
            elif expected == "a\rb":
                assert actual == "a_x000D_b"
            else:
                assert actual == expected


def test_literal_excel_escape_header_preserves_cell_and_table_name(tmp_path: Path) -> None:
    content = _export(tmp_path, (Column(name="_x0001_", data_type="VARCHAR"),), [])
    cells, strings = _cells(content)
    assert strings[int(_cell_value(cells["A1"]))] == "_x005F_x0001_"
    with ZipFile(io.BytesIO(content)) as archive:
        table = ET.fromstring(archive.read("xl/tables/table1.xml"))
        column = table.find("s:tableColumns/s:tableColumn", NS)
        assert column is not None and column.get("name") == "_x005F_x0001_"


@pytest.mark.parametrize("name", ["a\x00b", "a\x01b", "a\tb", "a\nb", "a\rb", "a\uffffb"])
def test_control_headers_are_rejected_without_repair(tmp_path: Path, name: str) -> None:
    with pytest.raises(ExcelExportError) as caught:
        _export(tmp_path, (Column(name=name, data_type="VARCHAR"),), [])
    assert caught.value.reason == ExcelExportReason.CHARACTERS
    assert list(tmp_path.iterdir()) == []


@pytest.mark.parametrize(
    ("value", "native"),
    [
        (True, True),
        (False, True),
        (999_999_999_999_999, True),
        (10**15, False),
        (-(10**15), False),
        (Decimal("123456789012345"), True),
        (Decimal("123456789012345.000000"), True),
        (Decimal("1234567890123456"), False),
        (Decimal("0.1234567890123456"), False),
        (Decimal("1E+309"), False),
        (Decimal("1E-9999"), False),
        (Decimal("1E-310"), False),
        (Decimal("NaN"), False),
        (1.25, True),
        (0.0, True),
        (1e-307, True),
        (sys.float_info.min, False),
        (sys.float_info.max, False),
        (-sys.float_info.max, False),
        (1e-310, False),
        (-1e-310, False),
        (math.nan, False),
        (math.inf, False),
        (-math.inf, False),
    ],
)
def test_numeric_values_preserve_precision(tmp_path: Path, value: object, native: bool) -> None:
    with localcontext() as context:
        context.prec = 3
        content = _export(tmp_path, (Column(name="value", data_type="DECIMAL(38, 16)"),), [(value,)])
    cells, strings = _cells(content)
    cell = cells["A2"]
    if native:
        assert cell.get("t") == ("b" if isinstance(value, bool) else None)
        if isinstance(value, bool):
            assert _cell_value(cell) == str(int(value))
        elif isinstance(value, float):
            assert float(_cell_value(cell)) == pytest.approx(value, rel=1e-15, abs=0)
        else:
            assert Decimal(_cell_value(cell)) == Decimal(str(value))
    else:
        assert cell.get("t") == "s"
        assert strings[int(_cell_value(cell))] == str(value)


@pytest.mark.parametrize(
    ("data_type", "value", "native", "serial"),
    [
        ("DATE", "2024-02-29", True, 45351),
        ("DATE", date(1900, 1, 1), True, 1),
        ("DATE", "1899-12-31", False, None),
        ("DATE", "infinity", False, None),
        ("DATE", "10000-01-01", False, None),
        ("DATE", "2024-02-30", False, None),
        ("TIMESTAMP", "2024-01-02 03:04:05.123000", True, 45293 + 11045.123 / 86400),
        ("TIMESTAMP", "2024-01-02 03:04:05.123456", False, None),
        ("TIMESTAMP", datetime(2024, 1, 1, microsecond=123000), True, 45292 + 0.123 / 86400),
        ("TIMESTAMP", datetime(2024, 1, 1, tzinfo=UTC), False, None),
        ("TIMESTAMP_NS", "2024-01-01 00:00:00.000000001", False, None),
        ("TIMESTAMP_NS", "2024-01-01 00:00:00", False, None),
        ("TIMESTAMP WITH TIME ZONE", "2024-01-01 00:00:00+00", False, None),
        ("TIME", "03:04:05.123", True, 11045.123 / 86400),
        ("TIME", time(3, 4, 5), True, 11045 / 86400),
        ("TIME", "24:00:00", False, None),
        ("TIME", "03:04:05.000001", False, None),
        ("TIME WITH TIME ZONE", "03:04:05+00", False, None),
        ("VARCHAR", "2024-01-01", False, None),
    ],
)
def test_temporal_native_values_and_exact_text_fallbacks(
    tmp_path: Path, data_type: str, value: object, native: bool, serial: float | None
) -> None:
    content = _export(tmp_path, (Column(name="value", data_type=data_type),), [(value,)])
    cells, strings = _cells(content)
    cell = cells["A2"]
    if native:
        assert cell.get("t") is None
        assert int(cell.attrib["s"]) > 0
        assert serial is not None
        assert float(_cell_value(cell)) == pytest.approx(serial, rel=0, abs=1e-10)
    else:
        assert cell.get("t") == "s"
        expected = value.isoformat() if isinstance(value, (date, datetime, time)) else str(value)
        assert strings[int(_cell_value(cell))] == expected


def test_first_excel_date_uses_correct_serial_for_date_and_datetime(tmp_path: Path) -> None:
    columns = (Column(name="date", data_type="DATE"), Column(name="timestamp", data_type="TIMESTAMP"))
    content = _export(tmp_path, columns, [("1900-01-01", "1900-01-01 12:00:00")])
    cells, _ = _cells(content)
    assert _cell_value(cells["A2"]) == "1"
    assert _cell_value(cells["B2"]) == "1.5"


def test_native_number_formats_and_column_defaults_preserve_decimal_scale(tmp_path: Path) -> None:
    columns = (
        Column(name="integer", data_type="BIGINT"),
        Column(name="price", data_type="DECIMAL(18,2)"),
        Column(name="other_price", data_type="DECIMAL(6,2)"),
        Column(name="text", data_type="VARCHAR"),
        Column(name="large_integer", data_type="BIGINT"),
    )
    content = _export(tmp_path, columns, [(12, Decimal("12.5"), Decimal("7.0"), "001", 10**15)])
    cells, strings = _cells(content)
    with ZipFile(io.BytesIO(content)) as archive:
        styles = ET.fromstring(archive.read("xl/styles.xml"))
        sheet = ET.fromstring(archive.read("xl/worksheets/sheet1.xml"))
    number_formats = {0: "General", 1: "0", 2: "0.00", 49: "@"}
    number_formats.update(
        {int(item.attrib["numFmtId"]): item.attrib["formatCode"] for item in styles.findall("s:numFmts/s:numFmt", NS)}
    )
    cell_formats = styles.findall("s:cellXfs/s:xf", NS)
    for address, expected in (("A2", "0"), ("B2", "0.00"), ("C2", "0.00"), ("D2", "@"), ("E2", "@")):
        cell_format = cell_formats[int(cells[address].attrib["s"])]
        assert number_formats[int(cell_format.attrib["numFmtId"])] == expected
    assert cells["B2"].get("s") == cells["C2"].get("s")
    assert cells["B2"].get("t") is None and _cell_value(cells["B2"]) == "12.5"
    assert strings[int(_cell_value(cells["E2"]))] == str(10**15)
    defaults = sheet.findall("s:cols/s:col", NS)
    for column in defaults:
        start = int(column.attrib["min"])
        default_format = cell_formats[int(column.attrib["style"])]
        expected = "0.00" if start in (2, 3) else "@" if start == 4 else "0"
        assert number_formats[int(default_format.attrib["numFmtId"])] == expected


def test_empty_result_has_blank_native_table_without_fabricated_values(tmp_path: Path) -> None:
    content = _export(tmp_path, (Column(name="a", data_type="INTEGER"),), [])
    cells, strings = _cells(content)
    assert set(cells) == {"A1"}
    assert strings == ["a"]
    with ZipFile(io.BytesIO(content)) as archive:
        table = ET.fromstring(archive.read("xl/tables/table1.xml"))
        assert table.get("ref") == "A1:A2"


@pytest.mark.parametrize(
    ("name", "value", "reason"),
    [
        ("h" * 256, "v", ExcelExportReason.HEADER),
        ("😀" * 128, "v", ExcelExportReason.HEADER),
        ("header", "v" * 32_768, ExcelExportReason.CELL_LENGTH),
        ("header", "😀" * 16_384, ExcelExportReason.CELL_LENGTH),
        ("bad\ud800", "v", ExcelExportReason.CHARACTERS),
        ("header", "bad\udfff", ExcelExportReason.CHARACTERS),
    ],
    ids=["long-header", "wide-header", "long-cell", "wide-cell", "surrogate-header", "surrogate-cell"],
)
def test_rejects_unrepresentable_headers_and_cells(
    tmp_path: Path, name: str, value: str, reason: ExcelExportReason
) -> None:
    with pytest.raises(ExcelExportError) as caught:
        column = Column.model_construct(name=name, data_type="VARCHAR")
        _export(tmp_path, (column,), [(value,)])
    assert caught.value.reason == reason
    assert list(tmp_path.iterdir()) == []


def test_accepts_exact_header_and_cell_limits(tmp_path: Path) -> None:
    content = _export(tmp_path, (Column(name="h" * 255, data_type="VARCHAR"),), [("a" * 32_767,)])
    cells, strings = _cells(content)
    assert len(strings[int(_cell_value(cells["A2"]))]) == 32_767


def test_guards_streaming_cell_count(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(xlsx_export, "MAX_EXCEL_CELLS", 3)
    columns = (Column(name="a", data_type="INTEGER"),)
    assert _export(tmp_path, columns, [(1,), (2,)])
    with pytest.raises(ExcelExportError) as caught:
        _export(tmp_path, columns, [(1,), (2,), (3,)])
    assert caught.value.reason == ExcelExportReason.CELL_COUNT
    assert list(tmp_path.iterdir()) == []


def test_guards_streaming_content_budget(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    columns = (Column(name="a", data_type="INTEGER"),)
    monkeypatch.setattr(xlsx_export, "MAX_EXCEL_CONTENT_BYTES", 5)
    assert _export(tmp_path, columns, [("雪",), (1,)])
    with pytest.raises(ExcelExportError) as caught:
        _export(tmp_path, columns, [("雪",), (12,)])
    assert caught.value.reason == ExcelExportReason.CONTENT_SIZE
    assert list(tmp_path.iterdir()) == []


def test_output_quota_and_repeated_failures_leave_no_scratch_files(tmp_path: Path) -> None:
    columns = (Column(name="value", data_type="VARCHAR"),)
    for _ in range(3):
        with pytest.raises(ExcelExportError) as caught:
            write_xlsx(
                columns, [("data",)], output_path=tmp_path / "result.xlsx", max_bytes=100, temp_directory=tmp_path
            )
        assert caught.value.reason == ExcelExportReason.RESOURCES
        assert list(tmp_path.iterdir()) == []
    assert _export(tmp_path, columns, [("data",)])


def test_bounded_file_never_writes_past_quota_even_after_seek() -> None:
    output = io.BytesIO()
    bounded = xlsx_export._BoundedFile(output, 5)
    bounded.write(b"12345")
    bounded.seek(0)
    bounded.write(b"abc")
    bounded.seek(0, io.SEEK_END)
    with pytest.raises(ExcelExportError):
        bounded.write(b"6")
    assert output.getvalue() == b"abc45"


def test_exact_zip_size_budget(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    workbook_class = xlsx_export._Workbook

    def fixed_workbook(output: object, options: dict[str, object]) -> Workbook:
        workbook = workbook_class(output, options)
        workbook.set_properties({"created": datetime(2026, 10, 17, tzinfo=UTC)})
        return workbook

    monkeypatch.setattr(xlsx_export, "_Workbook", fixed_workbook)
    columns = (Column(name="a", data_type="INTEGER"),)
    content = _export(tmp_path, columns, [(1,)])
    assert write_xlsx(
        columns, [(1,)], output_path=tmp_path / "result.xlsx", max_bytes=len(content), temp_directory=tmp_path
    )
    with pytest.raises(ExcelExportError) as caught:
        write_xlsx(
            columns, [(1,)], output_path=tmp_path / "result.xlsx", max_bytes=len(content) - 1, temp_directory=tmp_path
        )
    assert caught.value.reason == ExcelExportReason.RESOURCES
    assert list(tmp_path.iterdir()) == []


@pytest.mark.parametrize("columns", [(), (Column(name="a", data_type="INTEGER"),) * 16_385])
def test_rejects_invalid_column_dimensions(tmp_path: Path, columns: tuple[Column, ...]) -> None:
    with pytest.raises(ExcelExportError) as caught:
        _export(tmp_path, columns, [])
    assert caught.value.reason == ExcelExportReason.DIMENSIONS


def test_rejects_duplicate_headers(tmp_path: Path) -> None:
    with pytest.raises(ExcelExportError) as caught:
        _export(tmp_path, (Column(name="a", data_type="INTEGER"), Column(name="A", data_type="INTEGER")), [])
    assert caught.value.reason == ExcelExportReason.HEADER


def test_rejects_mismatched_rows(tmp_path: Path) -> None:
    with pytest.raises(ExcelExportError) as caught:
        _export(tmp_path, (Column(name="a", data_type="INTEGER"),), [(1, 2)])
    assert caught.value.reason == ExcelExportReason.DIMENSIONS


def test_original_row_error_survives_cleanup_failure(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    def broken_rows() -> Iterator[tuple[object, ...]]:
        yield (1,)
        raise RuntimeError("row source failed")

    def broken_close(self: object) -> None:
        raise OSError("private scratch path")

    monkeypatch.setattr(Workbook, "close", broken_close)
    with pytest.raises(RuntimeError, match="row source failed"):
        _export(tmp_path, (Column(name="a", data_type="INTEGER"),), broken_rows())
    assert list(tmp_path.iterdir()) == []


def test_file_creation_failure_has_safe_resource_message(tmp_path: Path) -> None:
    private_path = tmp_path / "missing" / "result.xlsx"
    with pytest.raises(ExcelExportError) as caught:
        write_xlsx((Column(name="a", data_type="INTEGER"),), [], output_path=private_path, max_bytes=10000)
    assert caught.value.reason == ExcelExportReason.RESOURCES
    assert str(tmp_path) not in str(caught.value)


@pytest.mark.parametrize("error_type", [OSError, FileCreateError, MemoryError])
def test_packaging_failures_clean_up_and_hide_paths(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, error_type: type[Exception]
) -> None:
    def fail_close(self: object) -> None:
        raise error_type(str(tmp_path))

    monkeypatch.setattr(Workbook, "close", fail_close)
    with pytest.raises(ExcelExportError) as caught:
        _export(tmp_path, (Column(name="a", data_type="INTEGER"),), [(1,)])
    assert caught.value.reason == ExcelExportReason.RESOURCES
    assert str(tmp_path) not in str(caught.value)
    assert list(tmp_path.iterdir()) == []


@pytest.mark.parametrize("tag", ["worksheet", "sst", "styleSheet", "cp:coreProperties"])
def test_mid_xml_failure_closes_handles_and_removes_scratch(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, tag: str
) -> None:
    start_tag = XMLwriter._xml_start_tag
    handles: list[TextIO] = []

    def fail_write(self: XMLwriter, name: str, attributes: object = ()) -> None:
        start_tag(self, name, attributes)
        if name == tag:
            handles.append(self.fh)
            self.fh.flush()
            raise OSError(errno.ENOSPC, str(tmp_path))

    columns = (Column(name="value", data_type="VARCHAR"),)
    try:
        with monkeypatch.context() as patch:
            patch.setattr(XMLwriter, "_xml_start_tag", fail_write)
            for _ in range(2):
                with pytest.raises(ExcelExportError) as caught:
                    _export(tmp_path, columns, [("data",)])
                assert caught.value.reason == ExcelExportReason.RESOURCES
                assert str(tmp_path) not in str(caught.value)
                assert handles and all(handle.closed for handle in handles)
                assert list(tmp_path.iterdir()) == []
    finally:
        for handle in handles:
            with suppress(OSError):
                handle.close()
    assert _export(tmp_path, columns, [("data",)])


def _export(tmp_path: Path, columns: tuple[Column, ...], rows: Iterable[tuple[object, ...]]) -> bytes:
    content = write_xlsx(
        columns, rows, output_path=tmp_path / "result.xlsx", max_bytes=1_000_000, temp_directory=tmp_path
    )
    assert list(tmp_path.iterdir()) == []
    return content


def _cells(content: bytes) -> tuple[dict[str, ET.Element], list[str]]:
    with ZipFile(io.BytesIO(content)) as archive:
        sheet = ET.fromstring(archive.read("xl/worksheets/sheet1.xml"))
        strings = ET.fromstring(archive.read("xl/sharedStrings.xml"))
        return (
            {cell.attrib["r"]: cell for cell in sheet.findall("s:sheetData/s:row/s:c", NS)},
            ["".join(item.itertext()) for item in strings.findall("s:si", NS)],
        )


def _cell_value(cell: ET.Element) -> str:
    value = cell.find("s:v", NS)
    assert value is not None and value.text is not None
    return value.text
