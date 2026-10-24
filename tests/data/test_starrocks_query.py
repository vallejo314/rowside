"""Exercise the StarRocks read policy against accepted and risky statements."""

import pytest

from rowside.data.starrocks_query import validate_starrocks_read
from rowside.domain.query_errors import InvalidSqlError


@pytest.mark.parametrize(
    "sql",
    [
        "SELECT `rank`, amount FROM orders WHERE amount > 5 LIMIT 10",
        "WITH q AS (SELECT order_id FROM orders) SELECT * FROM q",
        "SELECT count(*), sum(amount) FROM orders",
        "SELECT order_id FROM orders UNION ALL SELECT order_id FROM orders",
        "SELECT * FROM (SELECT order_id FROM orders) AS q",
        "SELECT '--literal' AS value",
        "SELECT CAST(amount AS DECIMAL(12,2)) AS amount FROM orders",
        "SELECT CASE WHEN amount > 10 THEN 'high' ELSE 'low' END AS band FROM orders",
        "SELECT EXTRACT(YEAR FROM placed_at) AS year FROM orders",
        "SELECT CURRENT_DATE AS today",
    ],
)
def test_accepts_scoped_reads(sql: str) -> None:
    assert validate_starrocks_read(sql, "rowside_demo") == sql


@pytest.mark.parametrize(
    "sql",
    [
        "SELECT 1; DROP TABLE orders",
        "INSERT INTO orders VALUES (1)",
        "WITH q AS (DELETE FROM orders) SELECT * FROM q",
        "SELECT /*+ SET_VAR(query_timeout=99999) */ * FROM orders",
        "SELECT 1 -- comment",
        "SELECT 1 # comment",
        "SELECT sleep(10)",
        "SELECT * FROM FILES('s3://example')",
        "SELECT @@version_comment",
        "SELECT * FROM orders FOR UPDATE",
        "SELECT * FROM other_db.orders",
        "SELECT * FROM information_schema.tables",
        "SELECT * FROM other_catalog.rowside_demo.orders",
        "SELECT * FROM orders INTO OUTFILE '/tmp/result'",
    ],
)
def test_rejects_unsafe_or_unscoped_sql(sql: str) -> None:
    with pytest.raises(InvalidSqlError):
        validate_starrocks_read(sql, "rowside_demo")


def test_rejects_a_system_database_as_the_configured_scope() -> None:
    with pytest.raises(InvalidSqlError, match="System databases"):
        validate_starrocks_read("SELECT TABLE_SCHEMA FROM information_schema.tables", "information_schema")
