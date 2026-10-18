"""Check Excel exports read complete, ordered snapshots before workbook conversion."""

import io
from pathlib import Path
from unittest.mock import Mock
from xml.etree import ElementTree
from zipfile import ZipFile

import duckdb
import pytest

from slack_parquet_viewer.data import snapshot_query
from slack_parquet_viewer.data.snapshot_query import fetch_snapshot_xlsx
from slack_parquet_viewer.data.sql_snapshot import SqlSnapshotCache
from slack_parquet_viewer.domain.excel_export import ExcelExportError, ExcelExportReason
from slack_parquet_viewer.domain.query_session import SnapshotExportRequest
from slack_parquet_viewer.domain.row_request import SortKey
from slack_parquet_viewer.domain.string_filter import ValuesFilter
from slack_parquet_viewer.domain.worker_limits import DEFAULT_MAX_EXPORT_MIB, MIB

_NS = {"s": "http://schemas.openxmlformats.org/spreadsheetml/2006/main"}


def test_xlsx_uses_the_full_frozen_result_and_active_grid_state(tmp_path: Path) -> None:
    with duckdb.connect(":memory:") as connection:
        cache = SqlSnapshotCache(connection)
        snapshot = cache.create(
            "SELECT id, CASE WHEN id % 2 = 1 THEN 'keep' ELSE 'skip' END AS status, "
            "CAST(id * 1.25 AS DECIMAL(18, 2)) AS amount, DATE '2026-10-17' AS day, "
            "repeat('x', 2000) AS note FROM range(1, 201) AS source(id) ORDER BY id LIMIT 137"
        )
        request = SnapshotExportRequest(
            result_id=snapshot.result_id,
            sorts=(SortKey(column="id", direction="desc"),),
            filters={"status": ValuesFilter(kind="values", values=("keep",))},
        )
        result = fetch_snapshot_xlsx(
            request,
            snapshot,
            connection=connection,
            output_path=tmp_path / "result.xlsx",
            max_bytes=DEFAULT_MAX_EXPORT_MIB * MIB,
            temp_directory=tmp_path,
        )
        cache.close()

    rows = _workbook_rows(result.content)
    assert rows[0] == ["id", "status", "amount", "day", "note"]
    assert [int(row[0]) for row in rows[1:]] == list(range(137, 0, -2))
    assert all(row[1] == "keep" and len(row[4]) == 2000 for row in rows[1:])
    with ZipFile(io.BytesIO(result.content)) as archive:
        table = ElementTree.fromstring(archive.read("xl/tables/table1.xml"))
        assert table.attrib["ref"] == "A1:E70"
    assert list(tmp_path.iterdir()) == []


@pytest.mark.parametrize(
    ("sql", "reason"),
    [
        ("SELECT repeat('x', 1000000) AS value", ExcelExportReason.CELL_LENGTH),
        ("SELECT repeat('x', 30000) AS value FROM range(600)", ExcelExportReason.CONTENT_SIZE),
        (
            "SELECT id AS a, id AS b, id AS c, id AS d, id AS e, id AS f FROM range(100000) AS source(id)",
            ExcelExportReason.CELL_COUNT,
        ),
    ],
)
def test_xlsx_preflight_rejects_oversize_before_starting_the_writer(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, sql: str, reason: ExcelExportReason
) -> None:
    writer = Mock(side_effect=AssertionError("writer must not start"))
    monkeypatch.setattr(snapshot_query, "write_xlsx", writer)
    with duckdb.connect(":memory:") as connection:
        cache = SqlSnapshotCache(connection)
        snapshot = cache.create(sql)
        with pytest.raises(ExcelExportError) as raised:
            fetch_snapshot_xlsx(
                SnapshotExportRequest(result_id=snapshot.result_id),
                snapshot,
                connection=connection,
                output_path=tmp_path / "result.xlsx",
                max_bytes=DEFAULT_MAX_EXPORT_MIB * MIB,
            )
        assert raised.value.reason is reason
        assert cache.get(snapshot.result_id) == snapshot
        cache.close()
    writer.assert_not_called()
    assert list(tmp_path.iterdir()) == []


def test_xlsx_text_projection_preserves_values_before_python_conversion(tmp_path: Path) -> None:
    with duckdb.connect(":memory:") as connection:
        cache = SqlSnapshotCache(connection)
        snapshot = cache.create(
            "SELECT TIMESTAMP_NS '2026-10-17 12:34:56.123456789' AS nanos, INTERVAL '1 month' AS duration, "
            "DATE 'infinity' AS forever, 1234567890123456789::HUGEINT AS identifier, "
            "0.1234567890123456789012345678::DECIMAL(38,28) AS precise, '=1+1' AS literal"
        )
        result = fetch_snapshot_xlsx(
            SnapshotExportRequest(result_id=snapshot.result_id),
            snapshot,
            connection=connection,
            output_path=tmp_path / "result.xlsx",
            max_bytes=DEFAULT_MAX_EXPORT_MIB * MIB,
        )
        cache.close()
    assert _workbook_rows(result.content)[1] == [
        "2026-10-17 12:34:56.123456789",
        "1 month",
        "infinity",
        "1234567890123456789",
        "0.1234567890123456789012345678",
        "=1+1",
    ]


def test_xlsx_filtered_empty_result_still_has_an_empty_native_table(tmp_path: Path) -> None:
    with duckdb.connect(":memory:") as connection:
        cache = SqlSnapshotCache(connection)
        snapshot = cache.create("SELECT 'present' AS status")
        result = fetch_snapshot_xlsx(
            SnapshotExportRequest(
                result_id=snapshot.result_id, filters={"status": ValuesFilter(kind="values", values=("absent",))}
            ),
            snapshot,
            connection=connection,
            output_path=tmp_path / "result.xlsx",
            max_bytes=DEFAULT_MAX_EXPORT_MIB * MIB,
        )
        cache.close()
    assert _workbook_rows(result.content) == [["status"]]
    with ZipFile(io.BytesIO(result.content)) as archive:
        table = ElementTree.fromstring(archive.read("xl/tables/table1.xml"))
        assert table.attrib["ref"] == "A1:A2"


def _workbook_rows(content: bytes) -> list[list[str]]:
    with ZipFile(io.BytesIO(content)) as archive:
        strings = ElementTree.fromstring(archive.read("xl/sharedStrings.xml"))
        values = ["".join(item.itertext()) for item in strings]
        sheet = ElementTree.fromstring(archive.read("xl/worksheets/sheet1.xml"))
        result = []
        for row in sheet.findall("s:sheetData/s:row", _NS):
            cells = []
            for cell in row:
                value = cell.find("s:v", _NS)
                text = "" if value is None or value.text is None else value.text
                cells.append(values[int(text)] if cell.attrib.get("t") == "s" else text)
            result.append(cells)
        return result
