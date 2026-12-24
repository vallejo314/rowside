"""Reject malformed or excessive workbook inputs without losing admitted datasets."""

from pathlib import Path
from unittest.mock import Mock
from zipfile import ZIP_DEFLATED, ZipFile

import duckdb
import pytest
import xlsxwriter

import rowside.data.excel.archive as archive_module
import rowside.data.excel.openpyxl_reader as reader_module
from rowside.data.excel.coordinates import parse_rectangle
from rowside.data.excel.openpyxl_reader import OpenpyxlExcelReader
from rowside.demo.fixtures.workbook import write_example_workbook
from rowside.domain.workbook import WorkbookError, WorkbookPreviewRequest, WorkbookSelection

_ZIP_LOCAL_FILE_HEADER = b"PK\x03\x04"
_ZIP_CENTRAL_DIR_HEADER = b"PK\x01\x02"
_UNSUPPORTED_ZIP_METHOD = 99


def test_expanded_size_admission_happens_before_loading_openpyxl(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    path = write_example_workbook(tmp_path / "large.xlsx")
    monkeypatch.setattr(archive_module, "_MAX_EXPANDED_BYTES", 100)
    loader = Mock(side_effect=AssertionError("Workbook loading must follow archive admission"))
    monkeypatch.setattr(reader_module, "load_workbook", loader)
    with duckdb.connect() as connection, pytest.raises(WorkbookError, match="expanded-size"):
        OpenpyxlExcelReader(path, connection)
    loader.assert_not_called()


@pytest.mark.parametrize("case", ["macro", "external_table", "xml_entity"])
def test_unsupported_packages_are_rejected(tmp_path: Path, case: str) -> None:
    path = write_example_workbook(tmp_path / "unsupported.xlsx")
    with ZipFile(path) as archive:
        parts = {name: archive.read(name) for name in archive.namelist()}
    if case == "macro":
        parts["[Content_Types].xml"] = parts["[Content_Types].xml"].replace(
            b"spreadsheetml.sheet.main+xml", b"ms-excel.sheet.macroEnabled.main+xml"
        )
    elif case == "external_table":
        part = "xl/worksheets/_rels/sheet1.xml.rels"
        parts[part] = parts[part].replace(
            b'Target="../tables/table1.xml"', b'Target="https://example.invalid/table.xml" TargetMode="External"'
        )
    else:
        parts["xl/worksheets/sheet1.xml"] = parts["xl/worksheets/sheet1.xml"].replace(
            b"<worksheet ", b'<!DOCTYPE worksheet [<!ENTITY test "value">]><worksheet ', 1
        )
    with ZipFile(path, "w", ZIP_DEFLATED) as archive:
        for name, value in parts.items():
            archive.writestr(name, value)
    with duckdb.connect() as connection, pytest.raises(WorkbookError):
        OpenpyxlExcelReader(path, connection)


def test_registry_capacity_rejection_keeps_existing_datasets(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    path = write_example_workbook(tmp_path / "selections.xlsx")
    monkeypatch.setattr(reader_module, "MAX_DATASETS", 1)
    with duckdb.connect() as connection:
        reader = OpenpyxlExcelReader(path, connection)
        try:
            selection = WorkbookSelection(sheet_id="1", table_name="Rates")
            first = reader.materialize(selection)
            with pytest.raises(WorkbookError):
                reader.materialize(WorkbookSelection(sheet_id="1", table_name="OrdersData"))
            assert reader.materialize(selection) == first
            reader.bind(first.dataset_id)
            assert connection.sql("SELECT count(*) FROM data").fetchone() == (3,)
        finally:
            reader.close()


def test_control_characters_are_bounded_on_preview_wire(tmp_path: Path) -> None:
    path = tmp_path / "controls.xlsx"
    with xlsxwriter.Workbook(path, {"constant_memory": True}) as book:
        sheet = book.add_worksheet()
        for row in range(50):
            sheet.write_row(row, 0, ["\t" * 1000] * 20)
    with duckdb.connect() as connection:
        reader = OpenpyxlExcelReader(path, connection)
        try:
            preview = reader.preview(WorkbookPreviewRequest(sheet_id="1"))
            assert len(preview.model_dump_json().encode("utf-8")) < 1024 * 1024
            assert all(cell.truncated for row in preview.rows for cell in row)
        finally:
            reader.close()


def test_selection_cell_limit_rejects_before_creating_sql_tables(tmp_path: Path) -> None:
    path = write_example_workbook(tmp_path / "cell-limit.xlsx")
    with duckdb.connect() as connection:
        reader = OpenpyxlExcelReader(path, connection)
        try:
            with pytest.raises(WorkbookError, match="500,000"):
                reader.materialize(WorkbookSelection(sheet_id="1", rectangle=parse_rectangle("A1:E100001")))
            assert connection.sql("SELECT count(*) FROM duckdb_tables() WHERE temporary").fetchone() == (0,)
        finally:
            reader.close()


def test_escaped_column_metadata_is_rejected_before_allocating_a_dataset(tmp_path: Path) -> None:
    path = tmp_path / "metadata.xlsx"
    with xlsxwriter.Workbook(path) as book:
        sheet = book.add_worksheet()
        sheet.write_row(0, 0, [" a" + "\t" * 1017 + f"{index:03}" for index in range(200)])
        sheet.write_row(1, 0, [True] * 200)
        sheet.write_row(2, 0, ["text"] * 200)
    with duckdb.connect() as connection:
        reader = OpenpyxlExcelReader(path, connection)
        try:
            with pytest.raises(WorkbookError, match="metadata"):
                reader.materialize(WorkbookSelection(sheet_id="1", rectangle=parse_rectangle("A1:GR3")))
            assert connection.sql("SELECT count(*) FROM duckdb_tables() WHERE temporary").fetchone() == (0,)
        finally:
            reader.close()


def test_shared_string_limits_follow_content_type_when_the_part_is_renamed(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    path = tmp_path / "alternate-strings.xlsx"
    with xlsxwriter.Workbook(path) as book:
        book.add_worksheet().write_column("A1", ["header", "one", "two", "three"])
    with ZipFile(path) as archive:
        parts = {name: archive.read(name) for name in archive.namelist()}
    parts["xl/strings.xml"] = parts.pop("xl/sharedStrings.xml")
    parts["[Content_Types].xml"] = parts["[Content_Types].xml"].replace(b"sharedStrings.xml", b"strings.xml")
    parts["xl/_rels/workbook.xml.rels"] = parts["xl/_rels/workbook.xml.rels"].replace(
        b"sharedStrings.xml", b"strings.xml"
    )
    with ZipFile(path, "w", ZIP_DEFLATED) as archive:
        for name, value in parts.items():
            archive.writestr(name, value)
    monkeypatch.setattr(archive_module, "_MAX_SHARED_STRING_ITEMS", 2)
    with duckdb.connect() as connection, pytest.raises(WorkbookError, match="item limit"):
        OpenpyxlExcelReader(path, connection)


def test_unsupported_zip_compression_is_a_known_workbook_failure(tmp_path: Path) -> None:
    path = write_example_workbook(tmp_path / "compression.xlsx")
    data = bytearray(path.read_bytes())
    first_local = data.index(_ZIP_LOCAL_FILE_HEADER)
    first_central = data.index(_ZIP_CENTRAL_DIR_HEADER)
    method = _UNSUPPORTED_ZIP_METHOD.to_bytes(2, "little")
    data[first_local + 8 : first_local + 10] = method
    data[first_central + 10 : first_central + 12] = method
    path.write_bytes(data)
    with duckdb.connect() as connection, pytest.raises(WorkbookError, match="compression"):
        OpenpyxlExcelReader(path, connection)
