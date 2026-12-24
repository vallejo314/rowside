"""Synthetic 400-row order fixture writers for Parquet, CSV, and JSON.

Generates repeatable local demo and Slack trial files from one deterministic
DuckDB query, creating parent directories and overwriting existing output.
"""

from pathlib import Path

import duckdb

from rowside.demo.fixtures.paths import DEFAULT_CSV_FIXTURE_PATH as DEFAULT_CSV_FIXTURE_PATH
from rowside.demo.fixtures.paths import DEFAULT_FIXTURE_PATH as DEFAULT_FIXTURE_PATH
from rowside.demo.fixtures.paths import DEFAULT_JSON_FIXTURE_PATH as DEFAULT_JSON_FIXTURE_PATH
from rowside.domain.file_format import FileFormat

_ORDERS_SQL = """
    SELECT
        id,
        CASE
            WHEN id % 17 = 0 THEN NULL
            WHEN (id - 1) % 3 = 0 THEN 'active'
            WHEN (id - 1) % 3 = 1 THEN 'pending'
            ELSE 'complete'
        END AS status,
        CAST(12.50 + id * 7.25 AS DECIMAL(10, 2)) AS amount,
        TIMESTAMP '2026-09-29 12:30:00' + (id - 1) * INTERVAL '1 hour' AS created_at,
        CASE
            WHEN id % 13 = 0
            THEN 'Customer requested a corrected invoice after changing the shipping address.'
            ELSE 'Example order ' || id
        END AS note,
        1 + ((id - 1) % 30) AS customer_id,
        CASE WHEN 1 + ((id - 1) % 30) = 4 THEN 'Café North'
             ELSE 'Customer ' || lpad((1 + ((id - 1) % 30))::VARCHAR, 2, '0') END AS customer_name,
        CASE id % 4 WHEN 0 THEN 'North' WHEN 1 THEN 'South' WHEN 2 THEN 'East' ELSE 'West' END AS region,
        CASE id % 3 WHEN 0 THEN 'store' WHEN 1 THEN 'web' ELSE 'partner' END AS sales_channel,
        1 + (id % 5) AS quantity,
        CAST((id % 7) * 1.25 AS DECIMAL(10, 2)) AS shipping_cost,
        id % 11 = 0 AS priority
    FROM range(1, 401) AS orders(id)
    ORDER BY id
"""


def write_example_parquet(path: Path) -> Path:
    """Write the 400-row synthetic orders dataset as Parquet and return `path`."""
    return _write_example(path, FileFormat.PARQUET)


def write_example_csv(path: Path) -> Path:
    """Write the 400-row synthetic orders dataset as headered CSV and return `path`."""
    return _write_example(path, FileFormat.CSV)


def write_example_json(path: Path) -> Path:
    """Write the 400-row synthetic orders dataset as a JSON array and return `path`."""
    return _write_example(path, FileFormat.JSON)


def main() -> None:
    """Generate `DEFAULT_FIXTURE_PATH` for the Pixi dev task and print its resolved path."""
    path = write_example_parquet(DEFAULT_FIXTURE_PATH)
    print(path.resolve())


def _write_example(path: Path, file_format: FileFormat) -> Path:
    """Keep all three fixture formats on one deterministic SQL dataset."""
    path.parent.mkdir(parents=True, exist_ok=True)
    with duckdb.connect(":memory:") as connection:
        orders = connection.sql(_ORDERS_SQL)
        if file_format is FileFormat.PARQUET:
            orders.write_parquet(str(path), overwrite=True)
        elif file_format is FileFormat.CSV:
            orders.write_csv(str(path), header=True)
        elif file_format is FileFormat.JSON:
            orders.create_view("_example_orders")
            connection.execute("COPY _example_orders TO ? (FORMAT JSON, ARRAY true)", [str(path)])
        else:
            raise ValueError("Unsupported fixture format")
    return path


if __name__ == "__main__":
    main()
