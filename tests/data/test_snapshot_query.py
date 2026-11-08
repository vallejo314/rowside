"""Exercise stable paging, grid state, and choices over cached SQL results."""

import csv
import io
import json
from pathlib import Path

import duckdb
import pytest

from rowside.data.duckdb_connection import open_restricted_source_connection
from rowside.data.snapshot_query import (
    _quote_nonfinite_json_tokens,
    fetch_snapshot_csv,
    fetch_snapshot_json_rows,
    fetch_snapshot_parquet,
    fetch_snapshot_rows,
    fetch_snapshot_values,
)
from rowside.data.sql_snapshot import SqlSnapshotCache
from rowside.demo.fixtures.orders import write_example_parquet
from rowside.domain.query_errors import InvalidSqlError, RowBlockTooLargeError
from rowside.domain.query_session import SnapshotExportRequest
from rowside.domain.row_block import MAX_BLOCK_RESPONSE_BYTES
from rowside.domain.row_request import RowRequest, SortKey
from rowside.domain.string_filter import ValueChoices, ValuesFilter
from rowside.domain.worker_limits import DEFAULT_MAX_EXPORT_MIB, MIB

DEFAULT_EXPORT_BYTES = DEFAULT_MAX_EXPORT_MIB * MIB


@pytest.mark.parametrize("count", [0, 50, 51, 100])
def test_grid_page_lookahead_marks_exact_boundaries(tmp_path: Path, count: int) -> None:
    path = write_example_parquet(tmp_path / "orders.parquet")
    with open_restricted_source_connection(path) as connection:
        connection.read_parquet(str(path)).create_view("data")
        cache = SqlSnapshotCache(connection)
        try:
            snapshot = cache.create(f"SELECT id FROM data ORDER BY id LIMIT {count}")
            first = fetch_snapshot_rows(RowRequest(start_row=0, end_row=50), snapshot, connection=connection)
            assert len(first.rows) == min(count, 50)
            assert first.end_of_result is (count <= 50)
            if count > 50:
                last = fetch_snapshot_rows(RowRequest(start_row=50, end_row=100), snapshot, connection=connection)
                assert len(last.rows) == count - 50
                assert last.end_of_result is True
        finally:
            cache.close()


@pytest.mark.parametrize("count", [0, 25, 26, 50])
def test_json_page_lookahead_marks_exact_boundaries(tmp_path: Path, count: int) -> None:
    path = write_example_parquet(tmp_path / "orders.parquet")
    with open_restricted_source_connection(path) as connection:
        connection.read_parquet(str(path)).create_view("data")
        cache = SqlSnapshotCache(connection)
        try:
            snapshot = cache.create(f"SELECT id FROM data ORDER BY id LIMIT {count}")
            first = fetch_snapshot_json_rows(RowRequest(start_row=0, end_row=25), snapshot, connection=connection)
            assert len(first.records) == min(count, 25)
            assert first.end_of_result is (count <= 25)
            if count > 25:
                last = fetch_snapshot_json_rows(RowRequest(start_row=25, end_row=50), snapshot, connection=connection)
                assert len(last.records) == count - 25
                assert last.end_of_result is True
        finally:
            cache.close()


def test_volatile_query_pages_one_frozen_result(tmp_path: Path) -> None:
    path = write_example_parquet(tmp_path / "orders.parquet")
    with open_restricted_source_connection(path) as connection:
        connection.read_parquet(str(path)).create_view("data")
        cache = SqlSnapshotCache(connection)
        snapshot = cache.create("SELECT id FROM data ORDER BY random()")
        first_request = RowRequest(start_row=0, end_row=50)
        first = fetch_snapshot_rows(first_request, snapshot, connection=connection)
        second = fetch_snapshot_rows(RowRequest(start_row=50, end_row=100), snapshot, connection=connection)
        assert first.rows == fetch_snapshot_rows(first_request, snapshot, connection=connection).rows
        assert len({row[0] for row in first.rows + second.rows}) == 100
        assert second.start_row == 50
        cache.close()


def test_grid_sorts_and_filters_apply_to_the_frozen_result(tmp_path: Path) -> None:
    path = write_example_parquet(tmp_path / "orders.parquet")
    with open_restricted_source_connection(path) as connection:
        connection.read_parquet(str(path)).create_view("data")
        cache = SqlSnapshotCache(connection)
        snapshot = cache.create("SELECT id, status FROM data ORDER BY id LIMIT 10")
        request = RowRequest(
            start_row=0,
            end_row=2,
            sorts=(SortKey(column="id", direction="desc"),),
            filters={"status": ValuesFilter(kind="values", values=("active",))},
        )
        first = fetch_snapshot_rows(request, snapshot, connection=connection)
        second = fetch_snapshot_rows(
            RowRequest(start_row=2, end_row=4, sorts=request.sorts, filters=request.filters),
            snapshot,
            connection=connection,
        )
        assert [row[0] for row in first.rows + second.rows] == [10, 7, 4, 1]
        assert second.end_of_result is True
        with pytest.raises(InvalidSqlError, match="sort column"):
            fetch_snapshot_rows(
                RowRequest(start_row=0, end_row=1, sorts=(SortKey(column="missing", direction="asc"),)),
                snapshot,
                connection=connection,
            )
        cache.close()


def test_picker_choices_come_from_one_limited_result(tmp_path: Path) -> None:
    path = write_example_parquet(tmp_path / "orders.parquet")
    with open_restricted_source_connection(path) as connection:
        connection.read_parquet(str(path)).create_view("data")
        cache = SqlSnapshotCache(connection)
        snapshot = cache.create('SELECT status AS "State Label" FROM data ORDER BY id LIMIT 4')
        assert fetch_snapshot_values("State Label", snapshot, connection=connection) == ValueChoices(
            values=("active", "complete", "pending")
        )
        with pytest.raises(InvalidSqlError, match="non-string"):
            other = cache.create("SELECT id FROM data LIMIT 1")
            fetch_snapshot_values("id", other, connection=connection)
        cache.close()


def test_json_page_matches_the_filtered_and_sorted_table(tmp_path: Path) -> None:
    path = write_example_parquet(tmp_path / "orders.parquet")
    with open_restricted_source_connection(path) as connection:
        connection.read_parquet(str(path)).create_view("data")
        cache = SqlSnapshotCache(connection)
        snapshot = cache.create("SELECT id, status, amount FROM data ORDER BY id LIMIT 10")
        request = RowRequest(
            start_row=0,
            end_row=2,
            sorts=(SortKey(column="id", direction="desc"),),
            filters={"status": ValuesFilter(kind="values", values=("active",))},
        )
        table = fetch_snapshot_rows(request, snapshot, connection=connection)
        first = fetch_snapshot_json_rows(request, snapshot, connection=connection)
        second = fetch_snapshot_json_rows(
            RowRequest(start_row=2, end_row=4, sorts=request.sorts, filters=request.filters),
            snapshot,
            connection=connection,
        )
        assert [json.loads(record)["id"] for record in first.records] == [row[0] for row in table.rows]
        assert [json.loads(record)["id"] for record in first.records + second.records] == [10, 7, 4, 1]
        assert first.start_row == 0
        assert second.end_of_result
        with pytest.raises(InvalidSqlError, match="sort column"):
            fetch_snapshot_json_rows(
                RowRequest(start_row=0, end_row=1, sorts=(SortKey(column="missing", direction="asc"),)),
                snapshot,
                connection=connection,
            )
        cache.close()


def test_csv_export_uses_the_full_filtered_and_sorted_result(tmp_path: Path) -> None:
    path = write_example_parquet(tmp_path / "orders.parquet")
    with open_restricted_source_connection(path) as connection:
        connection.read_parquet(str(path)).create_view("data")
        cache = SqlSnapshotCache(connection)
        snapshot = cache.create("SELECT id, status FROM data ORDER BY id LIMIT 10")
        request = SnapshotExportRequest(
            result_id=snapshot.result_id,
            sorts=(SortKey(column="id", direction="desc"),),
            filters={"status": ValuesFilter(kind="values", values=("active",))},
        )
        exported = fetch_snapshot_csv(request, snapshot, connection=connection, max_bytes=DEFAULT_EXPORT_BYTES)
        rows = list(csv.reader(io.StringIO(exported.content.decode(), newline="")))
        assert rows == [["id", "status"], ["10", "active"], ["7", "active"], ["4", "active"], ["1", "active"]]
        cache.close()


def test_csv_export_preserves_long_and_quoted_cells(tmp_path: Path) -> None:
    path = write_example_parquet(tmp_path / "orders.parquet")
    with open_restricted_source_connection(path) as connection:
        connection.read_parquet(str(path)).create_view("data")
        cache = SqlSnapshotCache(connection)
        snapshot = cache.create(
            "SELECT id, CASE id WHEN 1 THEN 'A,\"B\"' || chr(10) || 'C' "
            "ELSE repeat('x', 1500) END AS note FROM data WHERE id <= 2 ORDER BY id"
        )
        request = SnapshotExportRequest(result_id=snapshot.result_id)
        exported = fetch_snapshot_csv(request, snapshot, connection=connection, max_bytes=DEFAULT_EXPORT_BYTES)
        rows = list(csv.reader(io.StringIO(exported.content.decode(), newline="")))
        assert rows == [["id", "note"], ["1", 'A,"B"\nC'], ["2", "x" * 1500]]
        displayed = fetch_snapshot_rows(RowRequest(start_row=1, end_row=2), snapshot, connection=connection)
        assert isinstance(displayed.rows[0][1], str)
        assert len(displayed.rows[0][1]) < 1500
        cache.close()


def test_csv_export_neutralizes_spreadsheet_formulas_without_changing_numbers(tmp_path: Path) -> None:
    path = write_example_parquet(tmp_path / "orders.parquet")
    with open_restricted_source_connection(path) as connection:
        connection.read_parquet(str(path)).create_view("data")
        cache = SqlSnapshotCache(connection)
        snapshot = cache.create(
            "SELECT '=1+1' AS \"=header\", ' +1+1' AS spaced, '+1' AS plus, "
            "'-7' AS text_negative, -7 AS negative_number, '@cmd' AS at_text, "
            "'＝1+1' AS fullwidth, chr(10) || '=1+1' AS line_started, 'safe' AS plain, "
            "chr(9) || 'ordinary' AS tab_plain, chr(10) || 'hello' AS line_plain "
            "FROM data LIMIT 1"
        )
        exported = fetch_snapshot_csv(
            SnapshotExportRequest(result_id=snapshot.result_id),
            snapshot,
            connection=connection,
            max_bytes=DEFAULT_EXPORT_BYTES,
        )
        rows = list(csv.reader(io.StringIO(exported.content.decode(), newline="")))
        assert rows[0][0] == "\t=header"
        assert rows[1] == [
            "\t=1+1",
            "\t +1+1",
            "\t+1",
            "\t-7",
            "-7",
            "\t@cmd",
            "\t＝1+1",
            "\t\n=1+1",
            "safe",
            "\tordinary",
            "\nhello",
        ]
        assert exported.content.startswith(b'"\t=header",')
        cache.close()


def test_csv_export_rejects_oversized_result_without_partial_content(tmp_path: Path) -> None:
    path = write_example_parquet(tmp_path / "orders.parquet")
    with open_restricted_source_connection(path) as connection:
        connection.read_parquet(str(path)).create_view("data")
        cache = SqlSnapshotCache(connection)
        snapshot = cache.create("SELECT repeat('x', 256) AS note FROM data LIMIT 1")
        with pytest.raises(RowBlockTooLargeError, match="CSV export"):
            fetch_snapshot_csv(
                SnapshotExportRequest(result_id=snapshot.result_id),
                snapshot,
                connection=connection,
                max_bytes=256,
            )
        cache.close()


def test_parquet_export_preserves_types_and_full_filtered_order(tmp_path: Path) -> None:
    path = write_example_parquet(tmp_path / "orders.parquet")
    output_path = tmp_path / "scratch" / "result.parquet"
    output_path.parent.mkdir()
    with open_restricted_source_connection(path, export_path=output_path) as connection:
        connection.read_parquet(str(path)).create_view("data")
        cache = SqlSnapshotCache(connection)
        snapshot = cache.create("SELECT id, status, amount, created_at, note FROM data ORDER BY id LIMIT 15")
        request = SnapshotExportRequest(
            result_id=snapshot.result_id,
            sorts=(SortKey(column="id", direction="desc"),),
            filters={"status": ValuesFilter(kind="values", values=("active",))},
        )
        exported = fetch_snapshot_parquet(
            request, snapshot, connection=connection, output_path=output_path, max_bytes=DEFAULT_EXPORT_BYTES
        )
        assert not output_path.exists()
        downloaded = tmp_path / "download.parquet"
        downloaded.write_bytes(exported.content)
        with duckdb.connect(":memory:") as reader:
            rows = reader.read_parquet(str(downloaded)).fetchall()
            columns = reader.execute("DESCRIBE SELECT * FROM read_parquet(?)", [str(downloaded)]).fetchall()
        assert [row[0] for row in rows] == [13, 10, 7, 4, 1]
        assert [(column[0], column[1]) for column in columns] == [
            (column.name, column.data_type) for column in snapshot.columns
        ]
        assert rows[0][4] == "Customer requested a corrected invoice after changing the shipping address."
        cache.close()


def test_parquet_export_rejects_oversize_and_cleans_scratch(tmp_path: Path) -> None:
    path = write_example_parquet(tmp_path / "orders.parquet")
    output_path = tmp_path / "result.parquet"
    with open_restricted_source_connection(path, export_path=output_path) as connection:
        connection.read_parquet(str(path)).create_view("data")
        cache = SqlSnapshotCache(connection)
        snapshot = cache.create("SELECT id FROM data LIMIT 1")
        with pytest.raises(RowBlockTooLargeError, match="Parquet export"):
            fetch_snapshot_parquet(
                SnapshotExportRequest(result_id=snapshot.result_id),
                snapshot,
                connection=connection,
                output_path=output_path,
                max_bytes=32,
            )
        assert not output_path.exists()
        cache.close()


def test_json_page_keeps_nested_values_and_large_integers(tmp_path: Path) -> None:
    path = write_example_parquet(tmp_path / "orders.parquet")
    with open_restricted_source_connection(path) as connection:
        connection.read_parquet(str(path)).create_view("data")
        cache = SqlSnapshotCache(connection)
        snapshot = cache.create(
            'SELECT 9007199254740993::BIGINT AS "large id", '
            "{'codes': [1, 2]} AS details, NULL::VARCHAR AS missing, '42'::JSON AS mixed "
            "FROM data LIMIT 1"
        )
        page = fetch_snapshot_json_rows(RowRequest(start_row=0, end_row=1), snapshot, connection=connection)
        assert json.loads(page.records[0]) == {
            "large id": 9007199254740993,
            "details": {"codes": [1, 2]},
            "missing": None,
            "mixed": 42,
        }
        assert "9007199254740993" in page.records[0]
        cache.close()


def test_json_page_quotes_nonfinite_float_values(tmp_path: Path) -> None:
    path = write_example_parquet(tmp_path / "orders.parquet")
    with open_restricted_source_connection(path) as connection:
        connection.read_parquet(str(path)).create_view("data")
        cache = SqlSnapshotCache(connection)
        snapshot = cache.create(
            "SELECT id, CASE id WHEN 1 THEN 'NaN'::DOUBLE WHEN 2 THEN 'Infinity'::DOUBLE "
            "ELSE 1.5::DOUBLE END AS reading FROM data WHERE id <= 3 ORDER BY id"
        )
        page = fetch_snapshot_json_rows(RowRequest(start_row=0, end_row=3), snapshot, connection=connection)
        assert [json.loads(record)["reading"] for record in page.records] == ["NaN", "Infinity", 1.5]
        cache.close()


def test_json_page_quotes_nested_nonfinite_values(tmp_path: Path) -> None:
    path = write_example_parquet(tmp_path / "orders.parquet")
    with open_restricted_source_connection(path) as connection:
        connection.read_parquet(str(path)).create_view("data")
        cache = SqlSnapshotCache(connection)
        snapshot = cache.create(
            "SELECT ['NaN'::DOUBLE, 1.5::DOUBLE] AS readings, "
            "{'value': 'Infinity'::DOUBLE, "
            "'label': 'NaN and ' || chr(34) || 'Infinity' || chr(34)} AS details, "
            "MAP(['negative', 'finite'], ['-Infinity'::DOUBLE, 2.5::DOUBLE]) AS mapped, "
            "9007199254740993::BIGINT AS large_id FROM data LIMIT 1"
        )
        page = fetch_snapshot_json_rows(RowRequest(start_row=0, end_row=1), snapshot, connection=connection)
        record = page.records[0]
        assert json.loads(record, parse_constant=lambda value: pytest.fail(f"Nonstandard JSON: {value}")) == {
            "readings": ["NaN", 1.5],
            "details": {"value": "Infinity", "label": 'NaN and "Infinity"'},
            "mapped": {"negative": "-Infinity", "finite": 2.5},
            "large_id": 9007199254740993,
        }
        assert "9007199254740993" in record
        cache.close()


def test_nonfinite_json_rewrite_preserves_strings_and_number_spelling() -> None:
    record = r'{"text":"\"NaN\" and \\Infinity","exact":0.123456789012345678901,"value":-Infinity}'
    expected = r'{"text":"\"NaN\" and \\Infinity","exact":0.123456789012345678901,"value":"-Infinity"}'
    assert _quote_nonfinite_json_tokens(record) == expected


def test_json_page_rejects_a_response_over_the_byte_limit(tmp_path: Path) -> None:
    path = write_example_parquet(tmp_path / "orders.parquet")
    with open_restricted_source_connection(path) as connection:
        connection.read_parquet(str(path)).create_view("data")
        cache = SqlSnapshotCache(connection)
        snapshot = cache.create(f"SELECT repeat('x', {MAX_BLOCK_RESPONSE_BYTES}) AS note FROM data LIMIT 1")
        with pytest.raises(RowBlockTooLargeError, match="JSON page"):
            fetch_snapshot_json_rows(RowRequest(start_row=0, end_row=1), snapshot, connection=connection)
        cache.close()
