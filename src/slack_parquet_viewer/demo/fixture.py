"""Write a repeatable Parquet fixture for local viewer and Slack trials."""

from pathlib import Path

import duckdb

DEFAULT_FIXTURE_PATH = Path("data/example-orders.parquet")


def write_example_parquet(path: Path) -> Path:
    """Write the browser demo's 400 example orders with typed Parquet columns.

    Args:
        path: Destination for the generated fixture. Parent directories are created.

    Returns:
        The destination path, which can be passed to a later upload task.
    """
    path.parent.mkdir(parents=True, exist_ok=True)
    connection = duckdb.connect(":memory:")
    try:
        connection.sql(
            """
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
                END AS note
            FROM range(1, 401) AS orders(id)
            ORDER BY id
            """
        ).write_parquet(str(path), overwrite=True)
    finally:
        connection.close()
    return path


def main() -> None:
    """Generate the ignored local fixture from the Pixi dev task."""
    path = write_example_parquet(DEFAULT_FIXTURE_PATH)
    print(path.resolve())


if __name__ == "__main__":
    main()
