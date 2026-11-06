"""Exercise XLSX discovery, dataset binding, and export in the isolated worker."""

import asyncio
import io
import os
from datetime import date, datetime, time
from pathlib import Path
from zipfile import ZipFile

import duckdb
import pytest
import xlsxwriter

from rowside.demo.fixtures.workbook import write_example_workbook
from rowside.domain.query_errors import InvalidSqlError
from rowside.domain.query_request import QueryRowRequest
from rowside.domain.query_session import QueryApplyRequest, SnapshotExportRequest, SnapshotRowRequest
from rowside.domain.source_reader import XlsxReader
from rowside.domain.workbook import CellRectangle, WorkbookError, WorkbookPreviewRequest, WorkbookSelection
from rowside.worker.container.runner import ContainerWorkerSession
from rowside.worker.container.runtime import DEFAULT_WORKER_IMAGE


def test_workbook_ready_selection_independence_and_export(tmp_path: Path) -> None:
    path = write_example_workbook(tmp_path / "example.xlsx")

    async def exercise() -> None:
        async with ContainerWorkerSession(
            path, reader=XlsxReader(), image=os.environ.get("ROWSIDE_CONTAINER_TEST_IMAGE", DEFAULT_WORKER_IMAGE)
        ) as session:
            catalog = await session.workbook_catalog()
            assert [table.name for table in catalog.sheets[0].tables] == ["OrdersData", "Rates"]
            with pytest.raises(WorkbookError, match="Choose"):
                await session.fetch_schema()
            preview = await session.workbook_preview(
                WorkbookPreviewRequest(sheet_id="1", top=30, left=2, rows=6, columns=3)
            )
            assert preview.rows[3][0].value is None
            orders = await session.workbook_import(WorkbookSelection(sheet_id="1", table_name="OrdersData"))
            rates = await session.workbook_import(WorkbookSelection(sheet_id="1", table_name="Rates"))
            assert len(orders.columns) == 12
            assert orders.columns[-1].name == "note"
            assert (await session.fetch_schema(dataset_id=orders.dataset_id)).columns == orders.columns
            result = await session.run_query(
                QueryRowRequest(
                    sql="SELECT order_id, line_total FROM data ORDER BY order_id",
                    dataset_id=orders.dataset_id,
                    start_row=0,
                    end_row=50,
                )
            )
            assert len(result.block.rows) == 20
            assert result.block.rows[0] == ("ORD-001", 27.0)
            other = await session.run_query(
                QueryRowRequest(
                    sql="SELECT region FROM data ORDER BY region", dataset_id=rates.dataset_id, start_row=0, end_row=50
                )
            )
            assert len(other.block.rows) == 3
            assert (
                await session.fetch_query_rows(SnapshotRowRequest(result_id=result.result_id, start_row=0, end_row=1))
            ).rows == (("ORD-001", 27.0),)
            exported = await session.fetch_query_export("xlsx", SnapshotExportRequest(result_id=result.result_id))
            with ZipFile(io.BytesIO(exported.content)) as archive:
                assert "xl/tables/table1.xml" in archive.namelist()
            with pytest.raises(WorkbookError, match="expired"):
                await session.run_query(
                    QueryRowRequest(sql="SELECT * FROM data", dataset_id="f" * 32, start_row=0, end_row=1)
                )
            assert session.is_running

    asyncio.run(exercise())


def test_tall_narrow_workbook_import_is_not_limited_to_query_snapshot_rows(tmp_path: Path) -> None:
    path = tmp_path / "tall.xlsx"
    with xlsxwriter.Workbook(path, {"constant_memory": True}) as book:
        sheet = book.add_worksheet()
        sheet.write("A1", "id")
        for row in range(1, 100_006):
            sheet.write_number(row, 0, row)

    async def exercise() -> None:
        async with ContainerWorkerSession(
            path, reader=XlsxReader(), image=os.environ.get("ROWSIDE_CONTAINER_TEST_IMAGE", DEFAULT_WORKER_IMAGE)
        ) as session:
            dataset = await session.workbook_import(
                WorkbookSelection(sheet_id="1", rectangle=CellRectangle(top=1, left=1, bottom=100_006, right=1))
            )
            assert dataset.row_count == 100_005
            result = await session.run_query(
                QueryRowRequest(
                    sql="SELECT count(*) AS total FROM data", dataset_id=dataset.dataset_id, start_row=0, end_row=1
                )
            )
            assert result.block.rows == ((100_005,),)

    asyncio.run(exercise())


def test_failed_applies_reclaim_new_selections_and_keep_reused_datasets(tmp_path: Path) -> None:
    path = write_example_workbook(tmp_path / "apply.xlsx")

    async def exercise() -> None:
        async with ContainerWorkerSession(
            path, reader=XlsxReader(), image=os.environ.get("ROWSIDE_CONTAINER_TEST_IMAGE", DEFAULT_WORKER_IMAGE)
        ) as session:
            selection = WorkbookSelection(sheet_id="1", table_name="OrdersData")
            original = await session.workbook_import(selection)
            for selected in [selection] + [
                WorkbookSelection(sheet_id="1", rectangle=CellRectangle(top=4, left=2, bottom=bottom, right=3))
                for bottom in range(6, 17)
            ]:
                with pytest.raises(InvalidSqlError):
                    await session.apply_query(
                        QueryApplyRequest(sql="SELECT missing FROM data", workbook=selected, start_row=0, end_row=50)
                    )
            assert (await session.fetch_schema(dataset_id=original.dataset_id)).columns == original.columns
            restored = await session.apply_query(
                QueryApplyRequest(
                    sql="SELECT * FROM data",
                    workbook=WorkbookSelection(sheet_id="1", table_name="Rates"),
                    start_row=0,
                    end_row=50,
                )
            )
            assert restored.dataset is not None
            assert len(restored.block.rows) == 3
            assert session.is_running

    asyncio.run(exercise())


def test_original_dates_and_text_survive_worker_queries_and_export(tmp_path: Path) -> None:
    path = tmp_path / "fidelity.xlsx"
    with xlsxwriter.Workbook(path, {"date_1904": True}) as book:
        sheet = book.add_worksheet()
        sheet.write_row("A1", ["day", "stamp", "clock", "text", "literal"])
        sheet.write_datetime("A2", datetime(1904, 1, 1), book.add_format({"num_format": "yyyy-mm-dd"}))
        sheet.write_datetime("B2", datetime(1904, 1, 1, 12, 30), book.add_format({"num_format": "yyyy-mm-dd hh:mm:ss"}))
        sheet.write_datetime("C2", time(12, 30), book.add_format({"num_format": "hh:mm:ss"}))
        sheet.write_string("D2", "a\r\nb")
        sheet.write_string("E2", "_x000D_")

    async def exercise() -> None:
        async with ContainerWorkerSession(
            path, reader=XlsxReader(), image=os.environ.get("ROWSIDE_CONTAINER_TEST_IMAGE", DEFAULT_WORKER_IMAGE)
        ) as session:
            preview = await session.workbook_preview(WorkbookPreviewRequest(sheet_id="1", top=2, rows=1, columns=5))
            expected_display = ("1904-01-01", "1904-01-01 12:30:00", "12:30:00", "a\r\nb", "_x000D_")
            assert tuple(cell.value for cell in preview.rows[0]) == expected_display
            dataset = await session.workbook_import(
                WorkbookSelection(sheet_id="1", rectangle=CellRectangle(top=1, left=1, bottom=2, right=5))
            )
            assert [column.data_type for column in dataset.columns] == [
                "DATE",
                "TIMESTAMP",
                "TIME",
                "VARCHAR",
                "VARCHAR",
            ]
            result = await session.run_query(
                QueryRowRequest(sql="SELECT * FROM data", dataset_id=dataset.dataset_id, start_row=0, end_row=1)
            )
            assert result.block.rows == (expected_display,)
            exported = await session.fetch_query_export("parquet", SnapshotExportRequest(result_id=result.result_id))
            downloaded = tmp_path / "fidelity.parquet"
            downloaded.write_bytes(exported.content)
            with duckdb.connect() as reader:
                assert reader.read_parquet(str(downloaded)).fetchall() == [
                    (date(1904, 1, 1), datetime(1904, 1, 1, 12, 30), time(12, 30), "a\r\nb", "_x000D_")
                ]

    asyncio.run(exercise())
