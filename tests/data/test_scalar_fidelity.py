"""Check exact values survive display, JSON formatting, and text exports."""

import csv
import io
import json
from decimal import Decimal
from pathlib import Path
from xml.etree import ElementTree
from zipfile import ZipFile

import duckdb
import pytest

from slack_parquet_viewer.data import snapshot_query
from slack_parquet_viewer.data.snapshot_query import (
    fetch_snapshot_csv,
    fetch_snapshot_json_rows,
    fetch_snapshot_rows,
    fetch_snapshot_xlsx,
)
from slack_parquet_viewer.data.sql_snapshot import SqlSnapshotCache
from slack_parquet_viewer.domain.query_errors import RowBlockTooLargeError
from slack_parquet_viewer.domain.query_session import SnapshotExportRequest
from slack_parquet_viewer.domain.row_request import RowRequest


@pytest.mark.parametrize(
    ("expression", "expected"),
    [
        ("TIMESTAMP_NS '2026-10-17 12:34:56.123456789'", "2026-10-17 12:34:56.123456789"),
        ("TIME_NS '12:34:56.123456789'", "12:34:56.123456789"),
        ("DATE 'infinity'", "infinity"),
        ("DATE '-infinity'", "-infinity"),
        ("TIMESTAMP 'infinity'", "infinity"),
        ("TIMESTAMP '-infinity'", "-infinity"),
        ("INTERVAL '1 month'", "1 month"),
        ("INTERVAL '-1 month'", "-1 month"),
        ("DATE '2024-02-29'", "2024-02-29"),
        ("TIME WITH TIME ZONE '12:34:56.123456+05:30'", "12:34:56.123456+05:30"),
        ("TIMESTAMPTZ '2026-10-17 12:34:56.123456+05:30'", "2026-10-17 07:04:56.123456+00"),
    ],
)
def test_temporal_values_are_lossless_in_table_and_csv(expression: str, expected: str) -> None:
    with duckdb.connect() as connection:
        connection.execute("SET TimeZone = 'UTC'")
        cache = SqlSnapshotCache(connection)
        snapshot = cache.create(f"SELECT {expression} AS value UNION ALL SELECT NULL")
        rows = fetch_snapshot_rows(RowRequest(start_row=0, end_row=2), snapshot, connection=connection)
        assert rows.rows == ((expected,), (None,))
        exported = fetch_snapshot_csv(
            SnapshotExportRequest(result_id=snapshot.result_id), snapshot, connection=connection, max_bytes=4096
        )
        csv_rows = list(csv.reader(io.StringIO(exported.content.decode())))
        assert csv_rows == [["value"], ["\t" + expected if expected.startswith("-") else expected], [""]]
        cache.close()


@pytest.mark.parametrize(
    ("expression", "expected"),
    [
        ("[1.25::DECIMAL(10,2), NULL]", "[1.25, NULL]"),
        ("[1.25, NULL]::DECIMAL(10,2)[2]", "[1.25, NULL]"),
        ("[TIMESTAMP_NS '2026-10-17 12:34:56.123456789', NULL]", "['2026-10-17 12:34:56.123456789', NULL]"),
        ("[TIME_NS '12:34:56.123456789', NULL]", "['12:34:56.123456789', NULL]"),
        ("[TIMESTAMP '2026-10-17 12:34:56']::TIMESTAMP[1]", "[2026-10-17 12:34:56]"),
        ("[TIME '12:34:56']::TIME[1]", "[12:34:56]"),
        ("{'duration': INTERVAL '1 month'}", "{'duration': 1 month}"),
    ],
)
def test_nested_scalars_use_sql_text_in_table_csv_and_xlsx(expression: str, expected: str, tmp_path: Path) -> None:
    with duckdb.connect() as connection:
        cache = SqlSnapshotCache(connection)
        snapshot = cache.create(f"SELECT {expression} AS value")
        rows = fetch_snapshot_rows(RowRequest(start_row=0, end_row=1), snapshot, connection=connection)
        assert rows.rows == ((expected,),)
        request = SnapshotExportRequest(result_id=snapshot.result_id)
        exported = fetch_snapshot_csv(request, snapshot, connection=connection, max_bytes=4096)
        assert list(csv.reader(io.StringIO(exported.content.decode()))) == [["value"], [expected]]
        workbook = fetch_snapshot_xlsx(
            request, snapshot, connection=connection, output_path=tmp_path / "result.xlsx", max_bytes=100_000
        )
        with ZipFile(io.BytesIO(workbook.content)) as archive:
            strings = ElementTree.fromstring(archive.read("xl/sharedStrings.xml"))
            values = ["".join(item.itertext()) for item in strings]
            sheet = ElementTree.fromstring(archive.read("xl/worksheets/sheet1.xml"))
            cell = sheet.find('.//{*}c[@r="A2"]')
            assert cell is not None and cell.attrib["t"] == "s"
            index = cell.find("{*}v")
            assert index is not None and index.text is not None
            assert values[int(index.text)] == expected
        cache.close()


def test_json_keeps_scalar_and_nested_decimal_tokens() -> None:
    with duckdb.connect() as connection:
        cache = SqlSnapshotCache(connection)
        snapshot = cache.create(
            "SELECT 0.1234567890123456789012345678::DECIMAL(38,28) AS precise, "
            "{'amount': 9999999999999999.99::DECIMAL(18,2)} AS detail, "
            "[123456789012345678901234567890::HUGEINT] AS ids, 1e-150 AS exponent, "
            "concat('a', chr(34), ':{}[],', chr(92), chr(10), '雪') AS punctuation"
        )
        record = fetch_snapshot_json_rows(RowRequest(start_row=0, end_row=1), snapshot, connection=connection).records[
            0
        ]
        assert '"precise": 0.1234567890123456789012345678' in record
        assert '"amount": 9999999999999999.99' in record
        assert "\n    " in record
        assert json.loads(record, parse_float=Decimal) == {
            "precise": Decimal("0.1234567890123456789012345678"),
            "detail": {"amount": Decimal("9999999999999999.99")},
            "ids": [123456789012345678901234567890],
            "exponent": Decimal("1e-150"),
            "punctuation": 'a":{}[],\\\n雪',
        }
        cache.close()


def test_month_interval_keeps_calendar_semantics() -> None:
    with duckdb.connect() as connection:
        cache = SqlSnapshotCache(connection)
        snapshot = cache.create("SELECT INTERVAL '1 month' AS duration")
        exported = fetch_snapshot_csv(
            SnapshotExportRequest(result_id=snapshot.result_id), snapshot, connection=connection, max_bytes=4096
        )
        duration = list(csv.reader(io.StringIO(exported.content.decode())))[1][0]
        result = connection.execute("SELECT CAST(DATE '2026-01-31' + ?::INTERVAL AS VARCHAR)", [duration]).fetchone()
        assert result == ("2026-02-28 00:00:00",)
        cache.close()


def test_json_content_budget_is_shared_across_records(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(snapshot_query, "MAX_BLOCK_RESPONSE_BYTES", 1024)
    with duckdb.connect() as connection:
        cache = SqlSnapshotCache(connection)
        snapshot = cache.create("SELECT repeat('x', 600) AS value FROM range(2)")
        with pytest.raises(RowBlockTooLargeError, match="JSON page"):
            fetch_snapshot_json_rows(RowRequest(start_row=0, end_row=2), snapshot, connection=connection)
        cache.close()


@pytest.mark.parametrize("token", ["nan", "NAN", "-NaN", "Inf", "inf", "-INF", "inFinity", "-Infinity"])
def test_json_quotes_all_nonfinite_spellings_without_changing_strings(token: str) -> None:
    with duckdb.connect() as connection:
        cache = SqlSnapshotCache(connection)
        snapshot = cache.create(f"SELECT '{token}'::JSON AS reading, '{token}' AS literal")
        record = fetch_snapshot_json_rows(RowRequest(start_row=0, end_row=1), snapshot, connection=connection).records[
            0
        ]

        def reject_constant(value: str) -> None:
            pytest.fail(f"Unquoted nonfinite token: {value}")

        assert json.loads(record, parse_constant=reject_constant) == {"reading": token, "literal": token}
        cache.close()
