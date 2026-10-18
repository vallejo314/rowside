"""Preserve original workbook dates, text escapes, and selected row positions."""

from datetime import date, datetime, time
from pathlib import Path
from xml.etree import ElementTree as ET
from zipfile import ZIP_DEFLATED, ZipFile

import duckdb
import pytest
import xlsxwriter
from openpyxl import Workbook

from slack_parquet_viewer.data.excel.archive import parse_rectangle
from slack_parquet_viewer.data.excel.openpyxl_reader import OpenpyxlExcelReader
from slack_parquet_viewer.data.excel.text import decode_spreadsheet_text
from slack_parquet_viewer.domain.workbook import WorkbookPreviewRequest, WorkbookSelection


def test_1904_epoch_dates_keep_their_date_without_changing_time_only_cells(tmp_path: Path) -> None:
    path = tmp_path / "epoch.xlsx"
    with xlsxwriter.Workbook(path, {"date_1904": True}) as book:
        sheet = book.add_worksheet()
        day = book.add_format({"num_format": "yyyy-mm-dd"})
        stamp = book.add_format({"num_format": "yyyy-mm-dd hh:mm:ss"})
        clock = book.add_format({"num_format": "hh:mm:ss"})
        sheet.write_row("A1", ["day", "timestamp", "hidden time", "clock"])
        sheet.write_datetime("A2", datetime(1904, 1, 1), day)
        sheet.write_datetime("B2", datetime(1904, 1, 1, 12, 30), stamp)
        sheet.write_datetime("C2", datetime(1904, 1, 1, 12, 30), day)
        sheet.write_datetime("D2", time(12, 30), clock)
    with duckdb.connect() as connection:
        reader = OpenpyxlExcelReader(path, connection)
        try:
            selection = WorkbookSelection(sheet_id="1", rectangle=parse_rectangle("A1:D2"))
            inspected = reader.inspect(selection)
            assert [column.data_type for column in inspected.columns] == ["DATE", "TIMESTAMP", "TIMESTAMP", "TIME"]
            result = reader.materialize(selection)
            reader.bind(result.dataset_id)
            assert connection.sql("SELECT * FROM data").fetchall() == [
                (date(1904, 1, 1), datetime(1904, 1, 1, 12, 30), datetime(1904, 1, 1, 12, 30), time(12, 30))
            ]
            preview = reader.preview(WorkbookPreviewRequest(sheet_id="1", top=2, rows=1, columns=4))
            assert [cell.value for cell in preview.rows[0]] == [
                "1904-01-01",
                "1904-01-01 12:30:00",
                "1904-01-01 12:30:00",
                "12:30:00",
            ]
        finally:
            reader.close()


@pytest.mark.parametrize("inline", [False, True])
def test_original_escaped_text_and_literal_markers_survive_preview_and_import(tmp_path: Path, inline: bool) -> None:
    path = tmp_path / "escaped.xlsx"
    values = ["a\rb", "a\nb", "a\r\nb", "_x000D_", "_x005F_", "x005F_", "a\x01b", "😀", "_xD83D__xDE00_"]
    with xlsxwriter.Workbook(path, {"constant_memory": inline}) as book:
        sheet = book.add_worksheet()
        sheet.write_string("A1", "text")
        for index, value in enumerate(values, 1):
            sheet.write_string(index, 0, value)
    with ZipFile(path) as archive:
        parts = {name: archive.read(name) for name in archive.namelist()}
    part = "xl/worksheets/sheet1.xml" if inline else "xl/sharedStrings.xml"
    assert "😀".encode() in parts[part]
    parts[part] = parts[part].replace("😀".encode(), b"_xD83D__xDE00_")
    with ZipFile(path, "w", ZIP_DEFLATED) as archive:
        for name, content in parts.items():
            archive.writestr(name, content)
    with duckdb.connect() as connection:
        reader = OpenpyxlExcelReader(path, connection)
        try:
            selection = WorkbookSelection(sheet_id="1", rectangle=parse_rectangle(f"A1:A{len(values) + 1}"))
            result = reader.materialize(selection)
            reader.bind(result.dataset_id)
            assert connection.sql("SELECT * FROM data").fetchall() == [(value,) for value in values]
            preview = reader.preview(WorkbookPreviewRequest(sheet_id="1", top=2, rows=len(values), columns=1))
            assert [row[0].value for row in preview.rows] == values
        finally:
            reader.close()


def test_explicit_iso_time_keeps_its_type_even_with_a_date_format(tmp_path: Path) -> None:
    path = tmp_path / "iso-time.xlsx"
    book = Workbook(iso_dates=True)
    book.epoch = datetime(1904, 1, 1)
    sheet = book.active
    assert sheet is not None
    sheet["A1"] = "time"
    sheet["A2"] = time(12, 30)
    sheet["A2"].number_format = "yyyy-mm-dd"
    book.save(path)
    with duckdb.connect() as connection:
        reader = OpenpyxlExcelReader(path, connection)
        try:
            result = reader.materialize(WorkbookSelection(sheet_id="1", rectangle=parse_rectangle("A1:A2")))
            reader.bind(result.dataset_id)
            assert result.columns[0].data_type == "TIME"
            assert connection.sql("SELECT * FROM data").fetchall() == [(time(12, 30),)]
        finally:
            reader.close()


def test_cached_formula_text_decodes_original_markers_once(tmp_path: Path) -> None:
    path = tmp_path / "cached-text.xlsx"
    with xlsxwriter.Workbook(path) as book:
        sheet = book.add_worksheet()
        sheet.write("A1", "result")
        sheet.write_formula("A2", '="text"', None, "_x000D_")
        sheet.write_formula("A3", '="text"', None, "_x005F_x000D_")
    with duckdb.connect() as connection:
        reader = OpenpyxlExcelReader(path, connection)
        try:
            result = reader.materialize(WorkbookSelection(sheet_id="1", rectangle=parse_rectangle("A1:A3")))
            reader.bind(result.dataset_id)
            assert connection.sql("SELECT * FROM data").fetchall() == [("\r",), ("_x000D_",)]
        finally:
            reader.close()


@pytest.mark.parametrize(
    "encoded, expected",
    [("_x000D_", "\r"), ("_x005F_x000D_", "_x000D_"), ("_x005F_x005F_", "_x005F_"), ("_xD83D__xDE00_", "😀")],
)
def test_original_text_escapes_decode_once(encoded: str, expected: str) -> None:
    assert decode_spreadsheet_text(encoded) == expected


def test_headerless_native_table_retains_its_first_data_row(tmp_path: Path) -> None:
    path = tmp_path / "headerless.xlsx"
    with xlsxwriter.Workbook(path) as book:
        sheet = book.add_worksheet()
        sheet.add_table(
            "B4:C6",
            {
                "name": "Headerless",
                "header_row": False,
                "columns": [{"header": "id"}, {"header": "amount"}],
                "data": [["001", 1], ["002", 2], ["003", 3]],
            },
        )
    with duckdb.connect() as connection:
        reader = OpenpyxlExcelReader(path, connection)
        try:
            result = reader.materialize(WorkbookSelection(sheet_id="1", table_name="Headerless"))
            assert [column.name for column in result.columns] == ["id", "amount"]
            assert result.row_count == 3
            reader.bind(result.dataset_id)
            assert connection.sql("SELECT * FROM data").fetchall() == [("001", 1), ("002", 2), ("003", 3)]
        finally:
            reader.close()


def test_hidden_and_filter_hidden_rows_remain_in_the_selection(tmp_path: Path) -> None:
    path = tmp_path / "hidden-rows.xlsx"
    with xlsxwriter.Workbook(path) as book:
        sheet = book.add_worksheet()
        sheet.write_column("A1", ["id", "visible", "hidden", "filtered", "last"])
        sheet.set_row(2, None, None, {"hidden": True})
        sheet.autofilter("A1:A5")
        sheet.filter_column(0, "x != filtered")
        sheet.set_row(3, None, None, {"hidden": True})
    with duckdb.connect() as connection:
        reader = OpenpyxlExcelReader(path, connection)
        try:
            result = reader.materialize(WorkbookSelection(sheet_id="1", rectangle=parse_rectangle("A1:A5")))
            reader.bind(result.dataset_id)
            assert connection.sql("SELECT * FROM data").fetchall() == [
                ("visible",),
                ("hidden",),
                ("filtered",),
                ("last",),
            ]
        finally:
            reader.close()


def test_rich_text_escape_boundaries_and_phonetics_do_not_change_the_visible_text(tmp_path: Path) -> None:
    path = tmp_path / "rich.xlsx"
    with xlsxwriter.Workbook(path, {"constant_memory": True}) as book:
        sheet = book.add_worksheet()
        sheet.write("A1", "text")
        sheet.write("A2", "replace")
    namespace = "http://schemas.openxmlformats.org/spreadsheetml/2006/main"
    with ZipFile(path) as archive:
        parts = {name: archive.read(name) for name in archive.namelist()}
    root = ET.fromstring(parts["xl/worksheets/sheet1.xml"])
    cell = root.find(f'.//{{{namespace}}}c[@r="A2"]')
    assert cell is not None
    cell.clear()
    cell.attrib.update({"r": "A2", "t": "inlineStr"})
    inline = ET.SubElement(cell, f"{{{namespace}}}is")
    for text in ("_x00", "0D_", "a_x000D_b"):
        run = ET.SubElement(inline, f"{{{namespace}}}r")
        ET.SubElement(run, f"{{{namespace}}}t").text = text
    phonetic = ET.SubElement(inline, f"{{{namespace}}}rPh", {"sb": "0", "eb": "1"})
    ET.SubElement(phonetic, f"{{{namespace}}}t").text = "ignored"
    parts["xl/worksheets/sheet1.xml"] = ET.tostring(root)
    with ZipFile(path, "w", ZIP_DEFLATED) as archive:
        for name, data in parts.items():
            archive.writestr(name, data)
    with duckdb.connect() as connection:
        reader = OpenpyxlExcelReader(path, connection)
        try:
            result = reader.materialize(WorkbookSelection(sheet_id="1", rectangle=parse_rectangle("A1:A2")))
            reader.bind(result.dataset_id)
            assert connection.sql("SELECT * FROM data").fetchall() == [("_x000D_a\rb",)]
        finally:
            reader.close()
