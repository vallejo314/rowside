"""Run the StarRocks reader against a disposable isolated cluster."""

import asyncio
import os
from pathlib import Path
from uuid import uuid4

import pytest

from rowside.domain.db_resource import DatabaseResource
from rowside.domain.query_session import (
    QueryRunResult,
    SnapshotExportRequest,
    SnapshotExportResult,
    SnapshotJsonPage,
    SnapshotRowRequest,
)
from rowside.domain.row_block import RowBlock
from rowside.domain.row_request import RowRequest
from rowside.worker.errors import WorkerProcessError
from rowside.worker.pg_container import DatabaseContainerSession
from rowside.worker.pg_protocol import PgWorkerRequest
from sql.starrocks_demo import manage

pytestmark = pytest.mark.skipif(
    os.environ.get("ROWSIDE_STARROCKS_INTEGRATION") != "1", reason="Run through the StarRocks integration task"
)


def test_starrocks_worker_reads_and_pages_synthetic_orders(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    project = f"rowside-sr-it-{uuid4().hex[:8]}"
    monkeypatch.setattr(manage, "PROJECT_NAME", project)
    monkeypatch.setattr(manage, "STARROCKS_DEMO_NETWORK", f"{project}_database")
    monkeypatch.setattr(manage, "READER_SECRET_PATH", tmp_path / "reader.secret")
    try:
        manage._start()
        _add_oversized_fixture()
        asyncio.run(_exercise_worker(tmp_path, project))
    finally:
        manage._compose("down")


async def _exercise_worker(tmp_path: Path, project: str) -> None:
    resource = DatabaseResource(
        id="starrocks-demo",
        label="StarRocks Demo",
        kind="starrocks",
        team_id="T123",
        allowed_user_ids=frozenset({"U123"}),
        host="starrocks",
        port=9030,
        database="rowside_demo",
        username="rowside_reader",
        password_file=tmp_path / "reader.secret",
        docker_network="rowside-starrocks-demo_database",
        transport="starrocks_demo",
    ).model_copy(update={"docker_network": f"{project}_database"})
    tls_session = DatabaseContainerSession(resource.model_copy(update={"transport": "verify_full"}), root=manage.ROOT)
    with pytest.raises(WorkerProcessError):
        await tls_session.start()
    session = DatabaseContainerSession(resource, root=manage.ROOT)
    await session.start()
    try:
        metadata = await session.request(_request("metadata"))
        assert metadata.error is None, metadata.detail
        assert metadata.result["database_name"] == "rowside_demo"
        assert any(column["table_name"] == "orders" for column in metadata.result["columns"])
        assert not any(column["table_name"] == "private_orders" for column in metadata.result["columns"])

        run = await session.request(
            _request(
                "run",
                sql="SELECT order_id, customer_name, amount, big_value, payload FROM orders ORDER BY order_id",
                rows=RowRequest(start_row=0, end_row=50),
            )
        )
        assert run.error is None, run.detail
        result = QueryRunResult.model_validate(run.result)
        assert len(result.block.rows) == 50
        assert result.block.columns[2].data_type == "DECIMAL(12,2)"
        assert result.block.rows[0][0] == 1
        assert result.block.rows[6][1] == "Café Client"
        assert result.block.rows[6][3] == str((1 << 100) + 7)
        page = await session.request(
            _request(
                "rows",
                page=SnapshotRowRequest(result_id=result.result_id, start_row=200, end_row=240),
            )
        )
        assert page.error is None, page.detail
        block = RowBlock.model_validate(page.result)
        assert len(block.rows) == 40
        assert block.rows[0][0] == 201
        assert block.end_of_result

        json_page = await session.request(
            _request("json", page=SnapshotRowRequest(result_id=result.result_id, start_row=6, end_row=8))
        )
        assert json_page.error is None, json_page.detail
        records = SnapshotJsonPage.model_validate(json_page.result).records
        assert "Café Client" in records[0]
        assert str((1 << 100) + 7) in records[0]
        exported = await session.request(
            _request("export", export=SnapshotExportRequest(result_id=result.result_id), format="csv")
        )
        assert exported.error is None, exported.detail
        assert b"Caf\xc3\xa9 Client" in SnapshotExportResult.model_validate(exported.result).content

        oversized = await session.request(
            _request("run", sql="SELECT payload FROM oversized", rows=RowRequest(start_row=0, end_row=1))
        )
        assert oversized.error == "result_too_large"
        too_many = await session.request(
            _request(
                "run",
                sql="SELECT a.order_id FROM orders a CROSS JOIN orders b",
                rows=RowRequest(start_row=0, end_row=1),
            )
        )
        assert too_many.error == "result_too_large"
        assert too_many.detail == (
            "Query returns more than 10,000 rows. Add WHERE or LIMIT to run and export a smaller result."
        )
        private = await session.request(
            _request("run", sql="SELECT * FROM private_orders", rows=RowRequest(start_row=0, end_row=1))
        )
        assert private.error == "access_denied"

        casted = await session.request(
            _request(
                "run",
                sql="SELECT CAST(amount AS DECIMAL(38,2)) AS widened FROM orders ORDER BY widened LIMIT 3",
                rows=RowRequest(start_row=0, end_row=3),
            )
        )
        assert casted.error is None, casted.detail
        assert QueryRunResult.model_validate(casted.result).block.columns[0].data_type == "DECIMAL(38,2)"
        case_result = await session.request(
            _request(
                "run",
                sql="SELECT CASE WHEN amount > 10 THEN 'high' ELSE 'low' END AS band FROM orders LIMIT 3",
                rows=RowRequest(start_row=0, end_row=3),
            )
        )
        assert case_result.error is None, case_result.detail

        write = await session.request(
            _request("run", sql="DELETE FROM orders", rows=RowRequest(start_row=0, end_row=1))
        )
        assert write.error == "invalid_sql"
        hint = await session.request(
            _request(
                "run",
                sql="SELECT /*+ SET_VAR(query_timeout=99999) */ order_id FROM orders",
                rows=RowRequest(start_row=0, end_row=1),
            )
        )
        assert hint.error == "invalid_sql"
    finally:
        await session.close()


def _request(operation: str, **payload: object) -> PgWorkerRequest:
    return PgWorkerRequest.model_validate(
        {
            "request_id": uuid4().hex,
            "owner": "session",
            "viewer_key": "T123:U123",
            "operation": operation,
            **payload,
        }
    )


def _add_oversized_fixture() -> None:
    table = manage._admin_query(
        "CREATE TABLE rowside_demo.oversized (id BIGINT, payload JSON) "
        'DUPLICATE KEY(id) DISTRIBUTED BY HASH(id) BUCKETS 1 PROPERTIES ("replication_num" = "1");'
    )
    assert table.returncode == 0
    payload = '{"text":"' + "x" * 300_000 + '"}'
    insert = manage._admin_query(
        "INSERT INTO rowside_demo.oversized VALUES (1, parse_json(" + manage._sql_literal(payload) + "));"
    )
    assert insert.returncode == 0
    grant = manage._admin_query("GRANT SELECT ON TABLE rowside_demo.oversized TO USER 'rowside_reader'@'%';")
    assert grant.returncode == 0
