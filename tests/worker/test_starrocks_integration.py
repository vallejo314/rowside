"""Run the StarRocks reader against a disposable isolated cluster."""

import asyncio
import os
import subprocess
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
from rowside.worker.db_protocol import DatabaseWorkerRequest
from rowside.worker.errors import WorkerProcessError
from rowside.worker.pg_container import DatabaseContainerSession
from sql.starrocks_demo import compose_setup, manage
from sql.starrocks_demo.bootstrap import prepare_database
from tests.worker.starrocks_project import StarRocksProject

_ROOT = Path(__file__).resolve().parents[2]

pytestmark = pytest.mark.skipif(
    os.environ.get("ROWSIDE_STARROCKS_INTEGRATION") != "1", reason="Run through the StarRocks integration task"
)


def test_starrocks_worker_reads_and_pages_synthetic_orders(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    project = StarRocksProject(_ROOT, tmp_path / "reader.secret")
    try:
        project.start()
        _check_create_probes_leave_fixture_unchanged(project, monkeypatch)
        _add_oversized_fixture(project)
        asyncio.run(_exercise_worker(project))
        _exercise_existing_orders_upgrade(tmp_path, project)
    finally:
        project.compose("down")


def _check_create_probes_leave_fixture_unchanged(project: StarRocksProject, monkeypatch: pytest.MonkeyPatch) -> None:
    """Reject excess CREATE permission without retaining tables or changing orders."""
    password = project.reader_password
    queries = (
        "SHOW TABLES FROM rowside_demo;",
        "SHOW CREATE TABLE rowside_demo.orders;",
        "SELECT count(*), sum(order_id) FROM rowside_demo.orders;",
    )
    before = [project.admin_query(query) for query in queries]
    for result in before:
        result.check_returncode()
    with monkeypatch.context() as sidecar:
        sidecar.setattr(compose_setup, "_reader_query", project.reader_query)
        try:
            project.admin_query(
                "GRANT CREATE TABLE ON DATABASE rowside_demo TO USER 'rowside_reader'@'%';"
            ).check_returncode()
            with pytest.raises(RuntimeError, match="broader access"):
                compose_setup._verify_reader(password)
            after = [project.admin_query(query) for query in queries]
            for original, current in zip(before, after, strict=True):
                current.check_returncode()
                assert current.stdout == original.stdout
            with pytest.raises(ValueError, match="write privileges"):
                project.check()
            repeated = [project.admin_query(query) for query in queries]
            for original, current in zip(before, repeated, strict=True):
                current.check_returncode()
                assert current.stdout == original.stdout
        finally:
            project.admin_query(
                "REVOKE CREATE TABLE ON DATABASE rowside_demo FROM USER 'rowside_reader'@'%';"
            ).check_returncode()
        compose_setup._verify_reader(password)
        project.check()


async def _exercise_worker(project: StarRocksProject) -> None:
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
        password_file=project.reader_secret,
        docker_network="rowside-starrocks-demo_database",
        transport="starrocks_demo",
    ).model_copy(update={"docker_network": project.network_name})
    tls_session = DatabaseContainerSession(resource.model_copy(update={"transport": "verify_full"}), root=project.root)
    with pytest.raises(WorkerProcessError):
        await tls_session.start()
    session = DatabaseContainerSession(resource, root=project.root)
    await session.start()
    try:
        metadata = await session.request(_request("metadata"))
        assert metadata.error is None, metadata.detail
        assert metadata.result["database_name"] == "rowside_demo"
        order_columns = [
            column["column_name"] for column in metadata.result["columns"] if column["table_name"] == "orders"
        ]
        assert len(order_columns) == 12
        assert set(order_columns) >= {"region", "sales_channel", "quantity", "shipping_cost", "priority"}
        priority = next(column for column in metadata.result["columns"] if column["column_name"] == "priority")
        assert priority["data_type"] == "tinyint"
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
        all_columns = await session.request(
            _request(
                "run", sql="SELECT * FROM orders ORDER BY order_id LIMIT 1", rows=RowRequest(start_row=0, end_row=1)
            )
        )
        assert all_columns.error is None, all_columns.detail
        assert len(QueryRunResult.model_validate(all_columns.result).block.columns) == 12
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


def _request(operation: str, **payload: object) -> DatabaseWorkerRequest:
    return DatabaseWorkerRequest.model_validate(
        {
            "request_id": uuid4().hex,
            "owner": "session",
            "viewer_key": "T123:U123",
            "operation": operation,
            **payload,
        }
    )


def _add_oversized_fixture(project: StarRocksProject) -> None:
    table = project.admin_query(
        "CREATE TABLE rowside_demo.oversized (id BIGINT, payload JSON) "
        'DUPLICATE KEY(id) DISTRIBUTED BY HASH(id) BUCKETS 1 PROPERTIES ("replication_num" = "1");'
    )
    assert table.returncode == 0
    payload = '{"text":"' + "x" * 300_000 + '"}'
    insert = project.admin_query(f"INSERT INTO rowside_demo.oversized VALUES (1, parse_json('{payload}'));")
    assert insert.returncode == 0
    grant = project.admin_query("GRANT SELECT ON TABLE rowside_demo.oversized TO USER 'rowside_reader'@'%';")
    assert grant.returncode == 0


def _exercise_existing_orders_upgrade(tmp_path: Path, project: StarRocksProject) -> None:
    fresh = project.admin_query("SELECT sum(CASE WHEN priority THEN 1 ELSE 0 END) FROM rowside_demo.orders;")
    assert fresh.returncode == 0
    assert fresh.stdout.strip() == b"80"
    statements = (
        "CREATE TABLE rowside_demo.orders_legacy ("
        "order_id BIGINT, customer_name VARCHAR(80), status VARCHAR(20), "
        "amount DECIMAL(12,2), placed_at DATETIME, big_value LARGEINT, payload JSON) "
        "DUPLICATE KEY(order_id) DISTRIBUTED BY HASH(order_id) BUCKETS 4 "
        'PROPERTIES ("replication_num" = "1");',
        "INSERT INTO rowside_demo.orders_legacy "
        "SELECT order_id, customer_name, status, amount, placed_at, big_value, payload "
        "FROM rowside_demo.orders;",
        "DROP TABLE rowside_demo.orders;",
        "ALTER TABLE rowside_demo.orders_legacy RENAME orders;",
    )
    for statement in statements:
        result = project.admin_query(statement)
        assert result.returncode == 0, result.stderr.decode("utf-8", errors="replace")
    prepare_database(project.admin_query, "reader-password-for-upgrade-test")
    prepare_database(project.admin_query, "reader-password-for-upgrade-test")
    columns = project.admin_query("SHOW COLUMNS FROM rowside_demo.orders;")
    assert columns.returncode == 0
    assert len(columns.stdout.splitlines()) == 12
    rows = project.admin_query("SELECT count(*), count(region), count(sales_channel) FROM rowside_demo.orders;")
    assert rows.returncode == 0
    assert rows.stdout.strip() == b"240\t240\t240"
    true_count = project.admin_query("SELECT sum(CASE WHEN priority THEN 1 ELSE 0 END) FROM rowside_demo.orders;")
    assert true_count.returncode == 0
    assert true_count.stdout.strip() == b"0"
    partial = project.admin_query(
        "CREATE TABLE rowside_demo.orders_partial ("
        "order_id BIGINT, customer_name VARCHAR(80), status VARCHAR(20), "
        "amount DECIMAL(12,2), placed_at DATETIME, big_value LARGEINT, payload JSON, "
        "priority VARCHAR(12) DEFAULT 'Normal') "
        "DUPLICATE KEY(order_id) DISTRIBUTED BY HASH(order_id) BUCKETS 4 "
        'PROPERTIES ("replication_num" = "1");'
    )
    assert partial.returncode == 0, partial.stderr.decode("utf-8", errors="replace")
    copied = project.admin_query(
        "INSERT INTO rowside_demo.orders_partial "
        "(order_id, customer_name, status, amount, placed_at, big_value, payload, priority) "
        "SELECT order_id, customer_name, status, amount, placed_at, big_value, payload, "
        "CASE WHEN order_id % 3 = 0 THEN 'High' ELSE 'Normal' END FROM rowside_demo.orders;"
    )
    assert copied.returncode == 0, copied.stderr.decode("utf-8", errors="replace")
    high_count = project.admin_query("SELECT count(*) FROM rowside_demo.orders_partial WHERE priority = 'High';")
    assert high_count.returncode == 0
    assert high_count.stdout.strip() == b"80"
    assert project.admin_query("DROP TABLE rowside_demo.orders;").returncode == 0
    assert project.admin_query("ALTER TABLE rowside_demo.orders_partial RENAME orders;").returncode == 0
    _run_compose_setup(tmp_path, project)
    _run_compose_setup(tmp_path, project)
    reseeded = project.admin_query(
        "SELECT count(*), count(region), count(priority), "
        "sum(CASE WHEN priority THEN 1 ELSE 0 END) FROM rowside_demo.orders;"
    )
    assert reseeded.returncode == 0
    assert reseeded.stdout.strip() == b"240\t240\t240\t80"


def _run_compose_setup(tmp_path: Path, project: StarRocksProject) -> None:
    container_id = project.compose("ps", "-q", "starrocks").stdout.decode().strip()
    assert container_id
    secret = tmp_path / "compose-reader.secret"
    secret.touch(exist_ok=True)
    environment = {**os.environ, "ROWSIDE_STARROCKS_READER_PASSWORD": "Aa0_" * 4}
    result = subprocess.run(
        [
            "docker",
            "run",
            "--rm",
            "--network",
            f"container:{container_id}",
            "--mount",
            f"type=bind,source={project.root / 'sql' / 'starrocks_demo'},target=/setup/starrocks_demo,readonly",
            "--mount",
            f"type=bind,source={secret},target=/local/starrocks-demo-reader.secret",
            "--env",
            "ROWSIDE_STARROCKS_READER_PASSWORD",
            "--workdir",
            "/setup",
            "--entrypoint",
            "python3",
            "starrocks/allin1-ubuntu:4.0.14",
            "-m",
            "starrocks_demo.compose_setup",
        ],
        env=environment,
        capture_output=True,
        check=False,
    )
    assert result.returncode == 0, result.stderr.decode("utf-8", errors="replace")
    assert secret.read_text(encoding="utf-8").strip() == environment["ROWSIDE_STARROCKS_READER_PASSWORD"]
    with pytest.MonkeyPatch.context() as reader:
        reader.setattr(manage, "READER_SECRET_PATH", secret)
        assert manage._reader_password() == environment["ROWSIDE_STARROCKS_READER_PASSWORD"]
