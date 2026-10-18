"""Exercise workbook discovery, saved values, and immutable selected datasets."""

from datetime import date, datetime
from pathlib import Path
from zipfile import ZIP_DEFLATED, ZipFile

import duckdb
import pytest
import xlsxwriter

from slack_parquet_viewer.data.duckdb_connection import open_restricted_source_connection
from slack_parquet_viewer.data.excel.archive import parse_rectangle
from slack_parquet_viewer.data.excel.openpyxl_reader import OpenpyxlExcelReader
from slack_parquet_viewer.domain.workbook import WorkbookError, WorkbookPreviewRequest, WorkbookSelection


def test_discovers_multiple_tables_and_reads_an_exact_raw_rectangle(tmp_path: Path) -> None:
    path = _workbook(tmp_path)
    with open_restricted_source_connection(path) as connection:
        reader = OpenpyxlExcelReader(path, connection)
        try:
            catalog = reader.catalog()
            assert [sheet.name for sheet in catalog.sheets] == ["Orders", "Hidden"]
            assert catalog.sheets[1].hidden
            assert [table.name for table in catalog.sheets[0].tables] == ["OrdersData", "Rates"]
            preview = reader.preview(WorkbookPreviewRequest(sheet_id="1", top=14, left=2, rows=4, columns=3))
            assert [[cell.value for cell in row] for row in preview.rows] == [
                ["id", "amount", "active"],
                ["001", 5, True],
                [None, None, None],
                ["002", 8, False],
            ]
            dataset = reader.materialize(WorkbookSelection(sheet_id="1", rectangle=parse_rectangle("B14:D17")))
            assert dataset.row_count == 3
            reader.bind(dataset.dataset_id)
            assert connection.sql("SELECT * FROM data").fetchall() == [
                ("001", 5, True),
                (None, None, None),
                ("002", 8, False),
            ]
            assert [column.data_type for column in dataset.columns] == ["VARCHAR", "BIGINT", "BOOLEAN"]
        finally:
            reader.close()


def test_datasets_remain_independent_and_identical_selections_are_reused(tmp_path: Path) -> None:
    path = _workbook(tmp_path)
    with open_restricted_source_connection(path) as connection:
        reader = OpenpyxlExcelReader(path, connection)
        try:
            selection = WorkbookSelection(sheet_id="1", table_name="OrdersData")
            orders = reader.materialize(selection)
            rates = reader.materialize(WorkbookSelection(sheet_id="1", table_name="Rates"))
            assert reader.materialize(selection) == orders
            reader.bind(orders.dataset_id)
            assert connection.sql("SELECT count(*) FROM data").fetchone() == (2,)
            reader.bind(rates.dataset_id)
            assert connection.sql("SELECT * FROM data").fetchall() == [("A", 0.1)]
            reader.bind(orders.dataset_id)
            assert connection.sql('SELECT "order id" FROM data').fetchall() == [("001",), ("002",)]
            with pytest.raises(WorkbookError, match="expired"):
                reader.bind("a" * 32)
        finally:
            reader.close()


@pytest.mark.parametrize("cached", [3, "", 0, True])
def test_saved_formula_results_are_preserved(tmp_path: Path, cached: str | int | bool) -> None:
    path = tmp_path / "formula.xlsx"
    with xlsxwriter.Workbook(path) as book:
        sheet = book.add_worksheet()
        sheet.write("A1", "computed")
        sheet.write_formula("A2", "=1+2", None, cached)
    if cached == "":
        _replace_xml(path, "xl/worksheets/sheet1.xml", b'<c r="A2"', b'<c r="A2" t="str"')
    with open_restricted_source_connection(path) as connection:
        reader = OpenpyxlExcelReader(path, connection)
        try:
            result = reader.materialize(WorkbookSelection(sheet_id="1", rectangle=parse_rectangle("A1:A2")))
            reader.bind(result.dataset_id)
            assert connection.sql("SELECT * FROM data").fetchall() == [(cached,)]
            preview = reader.preview(WorkbookPreviewRequest(sheet_id="1", top=2, rows=1, columns=1))
            assert preview.rows[0][0].value == cached
        finally:
            reader.close()


@pytest.mark.parametrize("missing", [False, True])
def test_errors_and_missing_formula_caches_reject_without_destroying_an_existing_dataset(
    tmp_path: Path, missing: bool
) -> None:
    path = _workbook(tmp_path)
    if missing:
        _replace_xml(path, "xl/worksheets/sheet1.xml", b"<f>1+2</f><v>3</v>", b"<f>1+2</f>")
    with open_restricted_source_connection(path) as connection:
        reader = OpenpyxlExcelReader(path, connection)
        try:
            existing = reader.materialize(WorkbookSelection(sheet_id="1", table_name="Rates"))
            target = "B20:B21" if missing else "D20:D21"
            with pytest.raises(WorkbookError, match="B21" if missing else "D21") as failure:
                reader.materialize(WorkbookSelection(sheet_id="1", rectangle=parse_rectangle(target)))
            assert failure.value.failure.reason == ("missing_cache" if missing else "cell_error")
            reader.bind(existing.dataset_id)
            assert connection.sql("SELECT * FROM data").fetchall() == [("A", 0.1)]
        finally:
            reader.close()


def test_full_column_inference_preserves_mixed_values_and_unique_headers(tmp_path: Path) -> None:
    path = tmp_path / "mixed.xlsx"
    with xlsxwriter.Workbook(path) as book:
        sheet = book.add_worksheet()
        sheet.write_row(0, 0, ["id", "ID", "", "date"])
        sheet.write_row(1, 0, [5, 1, "001"])
        sheet.write_row(2, 0, ["oops", 2.5, "002"])
        sheet.write_datetime("D2", datetime(2026, 10, 17), book.add_format({"num_format": "yyyy-mm-dd"}))
        sheet.write_datetime("D3", datetime(2026, 10, 18, 12, 30), book.add_format({"num_format": "yyyy-mm-dd"}))
    with open_restricted_source_connection(path) as connection:
        reader = OpenpyxlExcelReader(path, connection)
        try:
            result = reader.materialize(WorkbookSelection(sheet_id="1", rectangle=parse_rectangle("A1:D3")))
            assert [(column.name, column.data_type) for column in result.columns] == [
                ("id", "VARCHAR"),
                ("ID_2", "DOUBLE"),
                ("column_3", "VARCHAR"),
                ("date", "TIMESTAMP"),
            ]
            assert any("mixed cell types" in warning for warning in result.warnings)
            reader.bind(result.dataset_id)
            assert connection.sql("SELECT * FROM data").fetchall() == [
                ("5", 1.0, "001", datetime(2026, 10, 17)),
                ("oops", 2.5, "002", datetime(2026, 10, 18, 12, 30)),
            ]
        finally:
            reader.close()


@pytest.mark.parametrize("date_1904", [False, True])
def test_date_system_and_date_only_types(tmp_path: Path, date_1904: bool) -> None:
    path = tmp_path / "dates.xlsx"
    with xlsxwriter.Workbook(path, {"date_1904": date_1904}) as book:
        sheet = book.add_worksheet()
        sheet.write("A1", "date")
        sheet.write_datetime("A2", datetime(2026, 10, 17), book.add_format({"num_format": "yyyy-mm-dd"}))
    with open_restricted_source_connection(path) as connection:
        reader = OpenpyxlExcelReader(path, connection)
        try:
            result = reader.materialize(WorkbookSelection(sheet_id="1", rectangle=parse_rectangle("A1:A2")))
            reader.bind(result.dataset_id)
            assert connection.sql("SELECT * FROM data").fetchall() == [(date(2026, 10, 17),)]
            assert result.columns[0].data_type == "DATE"
        finally:
            reader.close()


def test_merged_cells_require_an_unmerged_selection(tmp_path: Path) -> None:
    path = _workbook(tmp_path)
    with duckdb.connect() as connection:
        reader = OpenpyxlExcelReader(path, connection)
        try:
            preview = reader.preview(WorkbookPreviewRequest(sheet_id="1", rows=2, columns=3))
            assert preview.merges == (parse_rectangle("A1:C1"),)
            with pytest.raises(WorkbookError, match="A1:C1"):
                reader.materialize(WorkbookSelection(sheet_id="1", rectangle=parse_rectangle("A1:C3")))
        finally:
            reader.close()


def test_declared_dimensions_do_not_cut_off_selected_data(tmp_path: Path) -> None:
    path = _workbook(tmp_path)
    _replace_xml(path, "xl/worksheets/sheet1.xml", b'<dimension ref="A1:I21"/>', b'<dimension ref="A1"/>')
    with duckdb.connect() as connection:
        reader = OpenpyxlExcelReader(path, connection)
        try:
            preview = reader.preview(WorkbookPreviewRequest(sheet_id="1", top=14, left=2, rows=4, columns=3))
            assert preview.rows[3][0].value == "002"
        finally:
            reader.close()


@pytest.mark.parametrize("reference, expected_rows", [("A1:C5", 4), ("K30:L32", 2)])
def test_selected_rows_beyond_sheet_end_are_preserved(tmp_path: Path, reference: str, expected_rows: int) -> None:
    path = tmp_path / "short.xlsx"
    with xlsxwriter.Workbook(path) as book:
        sheet = book.add_worksheet()
        sheet.write_row("A1", ["id", "amount", "active"])
        sheet.write_row("A2", ["001", 5, True])
    with duckdb.connect() as connection:
        reader = OpenpyxlExcelReader(path, connection)
        try:
            result = reader.materialize(WorkbookSelection(sheet_id="1", rectangle=parse_rectangle(reference)))
            reader.bind(result.dataset_id)
            rows = connection.sql("SELECT * FROM data").fetchall()
            assert len(rows) == result.row_count == expected_rows
            assert all(value is None for value in rows[-1])
            preview = reader.preview(WorkbookPreviewRequest(sheet_id="1", top=30, left=11, rows=3, columns=2))
            assert len(preview.rows) == 3
            assert all(len(row) == 2 for row in preview.rows)
        finally:
            reader.close()


def test_table_header_flag_does_not_consume_another_dataset_slot(tmp_path: Path) -> None:
    path = _workbook(tmp_path)
    with duckdb.connect() as connection:
        reader = OpenpyxlExcelReader(path, connection)
        try:
            first = reader.materialize(WorkbookSelection(sheet_id="1", table_name="Rates"))
            second = reader.materialize(WorkbookSelection(sheet_id="1", table_name="Rates", has_headers=False))
            assert first == second
        finally:
            reader.close()


def test_numeric_widening_falls_back_to_text_when_double_would_change_an_integer(tmp_path: Path) -> None:
    path = tmp_path / "precision.xlsx"
    with xlsxwriter.Workbook(path) as book:
        sheet = book.add_worksheet()
        sheet.write_column("A1", ["value", 9_007_199_254_740_993, 1.5])
    _replace_xml(path, "xl/worksheets/sheet1.xml", b"<v>9007199254740992</v>", b"<v>9007199254740993</v>")
    with duckdb.connect() as connection:
        reader = OpenpyxlExcelReader(path, connection)
        try:
            result = reader.materialize(WorkbookSelection(sheet_id="1", rectangle=parse_rectangle("A1:A3")))
            reader.bind(result.dataset_id)
            assert connection.sql("SELECT * FROM data").fetchall() == [("9007199254740993",), ("1.5",)]
            preview = reader.preview(WorkbookPreviewRequest(sheet_id="1", top=2, rows=1, columns=1))
            assert preview.rows[0][0].value == "9007199254740993"
        finally:
            reader.close()


def test_excluded_table_totals_do_not_need_a_valid_cached_result(tmp_path: Path) -> None:
    path = tmp_path / "totals.xlsx"
    with xlsxwriter.Workbook(path) as book:
        sheet = book.add_worksheet()
        sheet.add_table(
            "A1:A4",
            {
                "name": "Totals",
                "total_row": True,
                "columns": [{"header": "amount", "total_function": "sum"}],
                "data": [[3], [4]],
            },
        )
        sheet.write_formula("A4", "=1/0", None, "#DIV/0!")
    with duckdb.connect() as connection:
        reader = OpenpyxlExcelReader(path, connection)
        try:
            result = reader.materialize(WorkbookSelection(sheet_id="1", table_name="Totals"))
            reader.bind(result.dataset_id)
            assert connection.sql("SELECT * FROM data").fetchall() == [(3,), (4,)]
        finally:
            reader.close()


def test_malformed_second_sheet_does_not_destroy_a_valid_dataset(tmp_path: Path) -> None:
    path = tmp_path / "bad-string.xlsx"
    with xlsxwriter.Workbook(path) as book:
        book.add_worksheet("First").write_column("A1", ["id", 1])
        book.add_worksheet("Second").write_column("A1", ["id", "text"])
    _replace_xml(
        path, "xl/worksheets/sheet2.xml", b'<c r="A2" t="s"><v>1</v></c>', b'<c r="A2" t="s"><v>999999</v></c>'
    )
    with duckdb.connect() as connection:
        reader = OpenpyxlExcelReader(path, connection)
        try:
            first = reader.materialize(WorkbookSelection(sheet_id="1", rectangle=parse_rectangle("A1:A2")))
            with pytest.raises(WorkbookError, match="malformed"):
                reader.materialize(WorkbookSelection(sheet_id="2", rectangle=parse_rectangle("A1:A2")))
            reader.bind(first.dataset_id)
            assert connection.sql("SELECT * FROM data").fetchall() == [(1,)]
        finally:
            reader.close()


def test_duplicate_sheet_names_are_rejected_before_library_name_lookup(tmp_path: Path) -> None:
    path = tmp_path / "duplicate.xlsx"
    with xlsxwriter.Workbook(path) as book:
        book.add_worksheet("First").write("A1", 1)
        book.add_worksheet("Second").write("A1", 2)
    _replace_xml(path, "xl/workbook.xml", b'name="Second"', b'name="First"')
    with duckdb.connect() as connection, pytest.raises(WorkbookError, match="unique"):
        OpenpyxlExcelReader(path, connection)


def test_inspection_does_not_consume_registry_slots_or_change_data(tmp_path: Path) -> None:
    path = _workbook(tmp_path)
    with duckdb.connect() as connection:
        reader = OpenpyxlExcelReader(path, connection)
        try:
            result = reader.materialize(WorkbookSelection(sheet_id="1", table_name="Rates"))
            reader.bind(result.dataset_id)
            for _ in range(10):
                inspection = reader.inspect(WorkbookSelection(sheet_id="1", table_name="OrdersData"))
                assert inspection.row_count == 2
                assert connection.sql("SELECT * FROM data").fetchall() == [("A", 0.1)]
        finally:
            reader.close()


def _workbook(tmp_path: Path) -> Path:
    path = tmp_path / "workbook.xlsx"
    with xlsxwriter.Workbook(path) as book:
        sheet = book.add_worksheet("Orders")
        sheet.merge_range("A1:C1", "Quarterly report")
        sheet.add_table(
            "B4:D6",
            {
                "name": "OrdersData",
                "columns": [{"header": "order id"}, {"header": "amount"}, {"header": "active"}],
                "data": [["001", 5, True], ["002", 8, False]],
            },
        )
        sheet.add_table(
            "H4:I5",
            {
                "name": "Rates",
                "columns": [{"header": "region"}, {"header": "rate"}],
                "data": [["A", 0.1]],
            },
        )
        sheet.write_row("B14", ["id", "amount", "active"])
        sheet.write_row("B15", ["001", 5, True])
        sheet.write_row("B17", ["002", 8, False])
        sheet.write("B20", "computed")
        sheet.write_formula("B21", "=1+2", None, 3)
        sheet.write("D20", "bad")
        sheet.write_formula("D21", "=1/0", None, "#DIV/0!")
        book.add_worksheet("Hidden").hide()
    return path


def _replace_xml(path: Path, part: str, old: bytes, new: bytes) -> None:
    with ZipFile(path) as archive:
        members = {name: archive.read(name) for name in archive.namelist()}
    assert old in members[part]
    members[part] = members[part].replace(old, new)
    with ZipFile(path, "w", ZIP_DEFLATED) as archive:
        for name, content in members.items():
            archive.writestr(name, content)
