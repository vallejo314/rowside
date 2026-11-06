"""Check the generated order fixtures and useful edge cases."""

import json
from datetime import datetime, timedelta
from decimal import Decimal
from pathlib import Path

import duckdb

from rowside.demo.fixtures.orders import write_example_csv, write_example_json, write_example_parquet

ORDER_COLUMNS = [
    "id",
    "status",
    "amount",
    "created_at",
    "note",
    "customer_id",
    "customer_name",
    "region",
    "sales_channel",
    "quantity",
    "shipping_cost",
    "priority",
]


def test_example_parquet_has_typed_rows_for_scrolling_and_sorting(tmp_path: Path) -> None:
    path = tmp_path / "nested" / "example-orders.parquet"
    assert write_example_parquet(path) == path
    assert path.is_file()

    connection = duckdb.connect(":memory:")
    try:
        relation = connection.read_parquet(str(path))
        assert relation.columns == ORDER_COLUMNS
        assert [str(data_type) for data_type in relation.types] == [
            "BIGINT",
            "VARCHAR",
            "DECIMAL(10,2)",
            "TIMESTAMP",
            "VARCHAR",
            "BIGINT",
            "VARCHAR",
            "VARCHAR",
            "VARCHAR",
            "BIGINT",
            "DECIMAL(10,2)",
            "BOOLEAN",
        ]
        summary = connection.execute(
            """SELECT count(*), count(*) FILTER (WHERE status IS NULL),
                      count(DISTINCT status), max(length(note))
               FROM read_parquet(?)""",
            [str(path)],
        ).fetchone()
        assert summary is not None
        row_count, null_statuses, status_count, longest_note = summary
        assert (row_count, null_statuses, status_count) == (400, 23, 3)
        assert longest_note > 60

        first, last = connection.execute(
            "SELECT id, amount, created_at FROM read_parquet(?) WHERE id IN (1, 400) ORDER BY id",
            [str(path)],
        ).fetchall()
        assert first == (1, Decimal("19.75"), datetime(2026, 9, 29, 12, 30))
        assert last == (400, Decimal("2912.50"), first[2] + timedelta(hours=399))
        assert connection.execute(
            "SELECT id FROM read_parquet(?) ORDER BY amount DESC LIMIT 1", [str(path)]
        ).fetchone() == (400,)
    finally:
        connection.close()


def test_example_csv_has_a_header_and_the_same_orders(tmp_path: Path) -> None:
    path = tmp_path / "nested" / "example-orders.csv"
    assert write_example_csv(path) == path

    with duckdb.connect(":memory:") as connection:
        relation = connection.read_csv(str(path), header=True, sample_size=-1)
        assert relation.columns == ORDER_COLUMNS
        assert connection.sql("SELECT count(*) FROM read_csv(?)", params=[str(path)]).fetchone() == (400,)
        assert relation.filter("id = 1").project("status, amount").fetchone() == ("active", Decimal("19.75"))
        assert relation.filter("id = 4").project("customer_id, customer_name").fetchone() == (4, "Café North")
        assert relation.filter("id = 29").project("customer_id, customer_name").fetchone() == (29, "Customer 29")


def test_example_json_has_the_same_orders_as_an_object_array(tmp_path: Path) -> None:
    path = tmp_path / "nested" / "example-orders.json"
    assert write_example_json(path) == path
    records = json.loads(path.read_text(encoding="utf-8"))
    assert isinstance(records, list)
    assert len(records) == 400
    assert records[0]["id"] == 1
    assert records[0]["status"] == "active"
    assert list(records[0]) == ORDER_COLUMNS
    assert records[0]["priority"] is False
    assert records[16]["status"] is None

    with duckdb.connect(":memory:") as connection:
        relation = connection.read_json(str(path), sample_size=-1)
        assert relation.columns == ORDER_COLUMNS
        assert relation.aggregate("count(*)").fetchone() == (400,)
