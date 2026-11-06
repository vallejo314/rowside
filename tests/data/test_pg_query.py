"""Check PostgreSQL statement acceptance before source execution."""

import pytest

from rowside.data.pg_query import validate_pg_read
from rowside.domain.query_errors import InvalidSqlError


@pytest.mark.parametrize(
    "sql",
    [
        "SELECT 1",
        "-- comment ;\nSELECT ';' AS semicolon",
        "WITH a AS (SELECT 1 AS n), b AS (SELECT n FROM a) SELECT sum(n) FROM b",
        "SELECT 1 UNION SELECT 2",
        "SELECT count(*) FROM public.orders",
    ],
)
def test_accepts_read_queries(sql: str) -> None:
    validate_pg_read(sql)


@pytest.mark.parametrize(
    "sql",
    [
        "SELECT 1; SELECT 2",
        "WITH x AS (DELETE FROM orders RETURNING *) SELECT * FROM x",
        "WITH x AS (SELECT 1 INTO copy) SELECT * FROM x",
        "SELECT * FROM orders FOR UPDATE",
        "SELECT 1 INTO copy",
        "UPDATE orders SET total = 0",
        "SELECT pg_sleep(1)",
        "SELECT repeat('x', 100000000)",
        "SELECT string_agg(status, '') FROM orders",
        "SELECT array_agg(status) FROM orders",
        "SELECT jsonb_agg(status) FROM orders",
        "SELECT concat(status, status) FROM orders",
        "SELECT status || status FROM orders",
        "SELECT public.side_effect()",
        "SELECT * FROM pg_proc",
        "BEGIN READ WRITE",
        "VACUUM",
    ],
)
def test_rejects_write_capable_queries(sql: str) -> None:
    with pytest.raises(InvalidSqlError):
        validate_pg_read(sql)
