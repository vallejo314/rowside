"""Exercise the real worker against a disposable isolated PostgreSQL project."""

import asyncio
import json
import os
import secrets
import subprocess
from datetime import UTC, datetime
from decimal import Decimal
from pathlib import Path
from typing import Any
from uuid import uuid4

import duckdb
import httpx2
import pytest
from aiodocker.containers import DockerContainer, DockerContainers
from fastapi import FastAPI

from rowside.auth.viewer_sessions import ViewerSessions
from rowside.domain.db_resource import DatabaseResource, DatabaseResourceRegistry
from rowside.domain.query_session import QueryRunResult, SnapshotExportRequest, SnapshotExportResult, SnapshotRowRequest
from rowside.domain.row_request import RowRequest
from rowside.domain.viewer_scope import DatabaseViewerScope
from rowside.domain.worker_limits import MIB, WorkerLimits
from rowside.hosted.db_client import DatabaseSupervisorClient
from rowside.hosted.db_query_api import create_database_query_router
from rowside.worker.db_container import DatabaseContainerSession
from rowside.worker.db_protocol import DatabaseWorkerRequest
from rowside.worker.db_supervisor import DatabaseWorkerSupervisor
from rowside.worker.supervisor.api import create_supervisor_app
from rowside.worker.supervisor.manager import WorkerSupervisor
from sql.demo import manage as pg_demo
from tests.worker.async_helpers import finish_test_task, wait_for_task_event

pytestmark = pytest.mark.skipif(
    os.environ.get("ROWSIDE_PG_INTEGRATION") != "1", reason="Explicit disposable Docker integration run only"
)

_ROOT = Path(__file__).resolve().parents[2]
_COMPOSE = _ROOT / "sql" / "demo" / "compose.yaml"


def test_real_postgres_worker(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    project = f"rowside-pg-test-{uuid4().hex[:10]}"
    admin_password = secrets.token_urlsafe(36)
    reader_password = secrets.token_urlsafe(36)
    environment = {**os.environ, "ROWSIDE_PG_ADMIN_PASSWORD": admin_password}
    compose = ["docker", "compose", "--project-name", project, "--file", str(_COMPOSE)]
    started = False
    try:
        subprocess.run([*compose, "up", "--detach", "--wait"], env=environment, check=True, capture_output=True)
        started = True
        container_id = subprocess.run([*compose, "ps", "-q", "db"], env=environment, check=True, capture_output=True)
        host_config = json.loads(
            subprocess.run(
                ["docker", "inspect", container_id.stdout.decode().strip()], check=True, capture_output=True
            ).stdout
        )[0]["HostConfig"]
        assert host_config["Memory"] == pg_demo.MAX_DEMO_DB_MEMORY_MIB * MIB
        assert host_config["MemorySwap"] == host_config["Memory"]
        admin_sql = [
            *compose,
            "exec",
            "--no-TTY",
            "db",
            "psql",
            "--username=postgres",
            "--dbname=rowside_demo",
            "--tuples-only",
            "--no-align",
            "--set=ON_ERROR_STOP=1",
        ]
        sample_sql = b"SELECT customer_id, status, amount_usd, notes FROM demo.orders WHERE order_id = 10001;\n"
        original = subprocess.run(admin_sql, env=environment, input=sample_sql, check=True, capture_output=True).stdout
        fresh_columns = subprocess.run(
            admin_sql,
            env=environment,
            input=(
                b"SELECT count(*) FROM information_schema.columns "
                b"WHERE table_schema = 'demo' AND table_name = 'orders';\n"
            ),
            check=True,
            capture_output=True,
        )
        assert fresh_columns.stdout.strip() == b"12"
        subprocess.run(
            admin_sql,
            env=environment,
            input=(
                b"ALTER TABLE demo.orders DROP COLUMN sales_channel, DROP COLUMN quantity, "
                b"DROP COLUMN shipping_cost, DROP COLUMN priority;\n"
                b"ALTER TABLE demo.orders ADD COLUMN priority text;\n"
                b"UPDATE demo.orders SET priority = CASE (order_id - 10000) % 3 "
                b"WHEN 0 THEN 'High' WHEN 1 THEN 'Normal' ELSE 'Low' END;\n"
            ),
            check=True,
            capture_output=True,
        )
        migration = (_ROOT / "sql" / "demo" / "upgrade-orders.sql").read_bytes()
        for _ in range(2):
            subprocess.run(admin_sql, env=environment, input=migration, check=True, capture_output=True)
        upgraded = subprocess.run(
            admin_sql,
            env=environment,
            input=(
                b"SELECT count(*), count(sales_channel), count(quantity), count(shipping_cost), count(priority), "
                b"count(*) FILTER (WHERE priority) FROM demo.orders;\n"
            ),
            check=True,
            capture_output=True,
        )
        assert upgraded.stdout.strip() == b"400|400|400|400|400|133"
        preserved = subprocess.run(admin_sql, env=environment, input=sample_sql, check=True, capture_output=True)
        assert preserved.stdout == original
        subprocess.run(
            [
                *compose,
                "exec",
                "--no-TTY",
                "db",
                "psql",
                "--username=postgres",
                "--dbname=rowside_demo",
                "--set=ON_ERROR_STOP=1",
            ],
            env=environment,
            input=f"ALTER ROLE rowside_reader PASSWORD '{reader_password}';\n".encode(),
            check=True,
            capture_output=True,
        )
        network_name = f"{project}_database"
        inspection = subprocess.run(["docker", "network", "inspect", network_name], check=True, capture_output=True)
        network = json.loads(inspection.stdout)[0]
        assert network["Internal"] is True
        assert network["Options"]["com.docker.network.bridge.gateway_mode_ipv4"] == "isolated"
        _probe_worker_network(network_name)
        (tmp_path / "reader.secret").write_text(reader_password, encoding="utf-8")
        with monkeypatch.context() as demo:
            demo.setattr(pg_demo, "COMPOSE_PATH", _COMPOSE)
            demo.setattr(pg_demo, "PROJECT_NAME", project)
            demo.setenv("ROWSIDE_PG_ADMIN_PASSWORD", admin_password)
            pg_demo._verify_reader(reader_password)
            _verify_reader_rejects_broad_grants(admin_sql, environment, reader_password)
        resource = DatabaseResource.model_construct(
            id="integration",
            label="Integration",
            kind="postgres",
            team_id="T123",
            allowed_user_ids=frozenset({"U123"}),
            host="db",
            port=5432,
            database="rowside_demo",
            username="rowside_reader",
            password_file=Path("reader.secret"),
            docker_network=network_name,
            transport="isolated_local",
        )
        for phase in ("create", "handshake"):
            asyncio.run(_exercise_cancelled_startup(resource, tmp_path, monkeypatch, phase))
        asyncio.run(_exercise(resource, tmp_path, compose, environment))
        asyncio.run(_exercise_api(resource, tmp_path))
        _compare_cursor_memory(network_name, reader_password)
    finally:
        if started:
            assert project.startswith("rowside-pg-test-")
            subprocess.run([*compose, "down", "--volumes"], env=environment, check=True, capture_output=True)


def _verify_reader_rejects_broad_grants(
    admin_sql: list[str], environment: dict[str, str], reader_password: str
) -> None:
    """Reject each extra grant without leaving probe rows or tables behind."""
    for privilege in ("INSERT ON demo.customers", "CREATE ON SCHEMA demo"):
        try:
            subprocess.run(
                admin_sql,
                env=environment,
                input=f"GRANT {privilege} TO rowside_reader;\n".encode(),
                check=True,
                capture_output=True,
            )
            with pytest.raises(ValueError, match="broader privileges"):
                pg_demo._verify_reader(reader_password)
            state = subprocess.run(
                admin_sql,
                env=environment,
                input=b"SELECT count(*), to_regclass('demo.denied') IS NULL FROM demo.customers;\n",
                check=True,
                capture_output=True,
            )
            assert state.stdout.strip() == b"30|t", (privilege, state.stdout)
        finally:
            subprocess.run(
                admin_sql,
                env=environment,
                input=f"REVOKE {privilege} FROM rowside_reader;\n".encode(),
                check=True,
                capture_output=True,
            )
    pg_demo._verify_reader(reader_password)


async def _exercise_cancelled_startup(
    resource: DatabaseResource, root: Path, monkeypatch: pytest.MonkeyPatch, phase: str
) -> None:
    """Observe container removal when startup is cancelled before creation returns or during the handshake."""
    session = DatabaseContainerSession(resource, root=root)
    entered, release = asyncio.Event(), asyncio.Event()
    with monkeypatch.context() as startup:
        original_create = DockerContainers.create
        original_read = session._read_line

        async def delayed_create(client: DockerContainers, *args: Any, **kwargs: Any) -> DockerContainer:
            container = await original_create(client, *args, **kwargs)
            entered.set()
            await release.wait()
            return container

        async def delayed_read() -> bytes:
            entered.set()
            await release.wait()
            return await original_read()

        if phase == "create":
            startup.setattr(DockerContainers, "create", delayed_create)
        else:
            startup.setattr(session, "_read_line", delayed_read)
        starting = asyncio.create_task(session.start())
        try:
            await wait_for_task_event(starting, entered)
            visible = subprocess.run(
                ["docker", "ps", "-a", "--filter", f"name=^{session.container_name}$", "--format", "{{.Names}}"],
                capture_output=True,
                check=True,
            )
            assert visible.stdout.decode().strip() == session.container_name
            starting.cancel()
            release.set()
            with pytest.raises(asyncio.CancelledError):
                await starting
            remaining = subprocess.run(
                ["docker", "ps", "-a", "--filter", f"name=^{session.container_name}$", "--format", "{{.Names}}"],
                capture_output=True,
                check=True,
            )
            assert not remaining.stdout.strip(), (phase, remaining.stdout)
        finally:
            await finish_test_task(starting, release)
            await session.close()


async def _exercise(resource: DatabaseResource, root: Path, compose: list[str], environment: dict[str, str]) -> None:
    session = DatabaseContainerSession(resource, root=root, limits=WorkerLimits(max_export_mib=1))
    await session.start()
    try:
        metadata = await session.request(_request("metadata"))
        assert metadata.error is None, metadata
        assert metadata.result["database_name"] == "rowside_demo"
        order_columns = [item["column_name"] for item in metadata.result["columns"] if item["table_name"] == "orders"]
        assert len(order_columns) == 12
        assert set(order_columns) >= {"sales_channel", "quantity", "shipping_cost", "priority"}
        run = await session.request(
            _request(
                "run",
                sql="SELECT order_id, notes FROM demo.orders WHERE order_id = 10001",
                rows=RowRequest(start_row=0, end_row=10),
            )
        )
        assert run.error is None, run
        result = QueryRunResult.model_validate(run.result)
        assert result.block.rows[0][0] == 10001
        subprocess.run(
            [
                *compose,
                "exec",
                "--no-TTY",
                "db",
                "psql",
                "--username=postgres",
                "--dbname=rowside_demo",
                "--set=ON_ERROR_STOP=1",
            ],
            env=environment,
            input=b"UPDATE demo.orders SET notes = 'changed' WHERE order_id = 10001;\n",
            check=True,
            capture_output=True,
        )
        page = await session.request(
            _request("rows", page=SnapshotRowRequest(result_id=result.result_id, start_row=0, end_row=10))
        )
        assert page.error is None, page
        assert page.result["rows"] == [list(row) for row in result.block.rows]
        fresh = await session.request(
            _request(
                "run",
                sql="SELECT order_id, notes FROM demo.orders WHERE order_id = 10001",
                rows=RowRequest(start_row=0, end_row=10),
            )
        )
        assert fresh.error is None, fresh
        assert fresh.result["block"]["rows"][0][1] == "changed"
        denied = await session.request(
            _request("run", sql="DELETE FROM demo.orders", rows=RowRequest(start_row=0, end_row=10))
        )
        assert denied.error == "invalid_sql"
        duplicate = await session.request(
            _request("run", sql="SELECT 1 AS x, 2 AS x", rows=RowRequest(start_row=0, end_row=10))
        )
        assert duplicate.error == "invalid_sql"
        typed = await session.request(
            _request(
                "run",
                sql=(
                    "SELECT 12.34::numeric(10,2) AS amount, "
                    "'2026-10-21 12:34:56+05'::timestamptz AS occurred, "
                    "'123e4567-e89b-12d3-a456-426614174000'::uuid AS identifier, "
                    "'{\"a\":1}'::jsonb AS payload, '\\x0102'::bytea AS blob, "
                    "NULL::text AS empty, true AS enabled, '127.0.0.1'::inet AS address"
                ),
                rows=RowRequest(start_row=0, end_row=1),
            )
        )
        assert typed.error is None, typed
        typed_id = QueryRunResult.model_validate(typed.result).result_id
        exported = await session.request(
            _request("export", export=SnapshotExportRequest(result_id=typed_id), format="parquet")
        )
        assert exported.error is None, exported
        excel = await session.request(
            _request("export", export=SnapshotExportRequest(result_id=typed_id), format="xlsx")
        )
        assert excel.error is None, excel
        assert SnapshotExportResult.model_validate(excel.result).content.startswith(b"PK")
        parquet = root / "typed.parquet"
        parquet.write_bytes(SnapshotExportResult.model_validate(exported.result).content)
        with duckdb.connect() as reader:
            record = reader.execute(
                "SELECT amount, occurred::VARCHAR, identifier::VARCHAR, payload::VARCHAR, "
                "blob, empty, enabled, address, typeof(occurred), typeof(amount) FROM read_parquet(?)",
                [str(parquet)],
            ).fetchone()
        assert record is not None
        assert record[0] == Decimal("12.34")
        assert datetime.fromisoformat(record[1]).astimezone(UTC).isoformat() == "2026-10-21T07:34:56+00:00"
        assert str(record[2]) == "123e4567-e89b-12d3-a456-426614174000"
        assert json.loads(record[3]) == {"a": 1}
        assert record[4] == b"\x01\x02"
        assert record[5] is None and record[6] is True and record[7] == "127.0.0.1"
        assert record[8] == "TIMESTAMP WITH TIME ZONE"
        assert record[9] == "DECIMAL(10,2)"
        scalar_json = await session.request(
            _request(
                "run",
                owner="json-scalar-session",
                viewer_key="T123:json-scalar",
                sql="""SELECT '"café"'::jsonb AS text_value, '"123"'::json AS numeric_text,
                    '"true"'::jsonb AS boolean_text, '"null"'::json AS null_text""",
                rows=RowRequest(start_row=0, end_row=1),
            )
        )
        assert scalar_json.error is None, scalar_json
        scalar_id = QueryRunResult.model_validate(scalar_json.result).result_id
        scalar_page = await session.request(
            _request(
                "json",
                owner="json-scalar-session",
                viewer_key="T123:json-scalar",
                page=SnapshotRowRequest(result_id=scalar_id, start_row=0, end_row=1),
            )
        )
        assert scalar_page.error is None, scalar_page
        assert json.loads(scalar_page.result["records"][0]) == {
            "text_value": "café",
            "numeric_text": "123",
            "boolean_text": "true",
            "null_text": "null",
        }
        subprocess.run(
            [*compose, "exec", "--no-TTY", "db", "psql", "--username=postgres", "--dbname=rowside_demo"],
            env=environment,
            input=b"UPDATE demo.orders SET notes = repeat('x', 262145) WHERE order_id = 10002;\n",
            check=True,
            capture_output=True,
        )
        oversized = await session.request(
            _request(
                "run",
                sql="SELECT notes FROM demo.orders WHERE order_id = 10002",
                rows=RowRequest(start_row=0, end_row=1),
            )
        )
        assert oversized.error == "result_too_large"
        subprocess.run(
            [*compose, "exec", "--no-TTY", "db", "psql", "--username=postgres", "--dbname=rowside_demo"],
            env=environment,
            input=b"UPDATE demo.orders SET notes = repeat('x', 5242880) WHERE order_id = 10002;\n",
            check=True,
            capture_output=True,
        )
        larger = await session.request(
            _request(
                "run",
                sql="SELECT notes FROM demo.orders WHERE order_id = 10002",
                rows=RowRequest(start_row=0, end_row=1),
            )
        )
        assert larger.error == "result_too_large"
        assert (await session.request(_request("metadata"))).error is None
        subprocess.run(
            [*compose, "exec", "--no-TTY", "db", "psql", "--username=postgres", "--dbname=rowside_demo"],
            env=environment,
            input=b"UPDATE demo.orders SET notes = repeat('x', 262144) WHERE order_id = 10003;\n",
            check=True,
            capture_output=True,
        )
        boundary = await session.request(
            _request(
                "run",
                owner="boundary-session",
                viewer_key="T123:boundary",
                sql="SELECT notes FROM demo.orders WHERE order_id = 10003",
                rows=RowRequest(start_row=0, end_row=1),
            )
        )
        assert boundary.error is None, boundary
        boundary_id = QueryRunResult.model_validate(boundary.result).result_id
        boundary_json = await session.request(
            _request(
                "json",
                owner="boundary-session",
                viewer_key="T123:boundary",
                page=SnapshotRowRequest(result_id=boundary_id, start_row=0, end_row=1),
            )
        )
        assert boundary_json.error is None, boundary_json
        assert len(json.loads(boundary_json.result["records"][0])["notes"]) == 262144
        wide_row_sql = "SELECT " + ", ".join(f"notes AS cell_{index}" for index in range(9))
        wide_row_sql += " FROM demo.orders WHERE order_id = 10003"
        wide_row = await session.request(_request("run", sql=wide_row_sql, rows=RowRequest(start_row=0, end_row=1)))
        assert wide_row.error == "result_too_large"
        assert wide_row.detail == "Result contains a row over 2 MiB"
        too_many = await session.request(
            _request(
                "run",
                sql="SELECT order_id FROM demo.orders CROSS JOIN demo.customers",
                rows=RowRequest(start_row=0, end_row=1),
            )
        )
        assert too_many.error == "result_too_large"
        assert too_many.detail == (
            "Query returns more than 10,000 rows. Add WHERE or LIMIT to run and export a smaller result."
        )
        slow_request = _request(
            "run",
            sql=(
                "SELECT count(*) FROM demo.orders AS a CROSS JOIN demo.orders AS b "
                "CROSS JOIN demo.orders AS c CROSS JOIN demo.customers AS d"
            ),
            rows=RowRequest(start_row=0, end_row=1),
        )
        slow = asyncio.create_task(session.request(slow_request))
        other_viewer = asyncio.create_task(session.request(_request("metadata", viewer_key="T123:U999")))
        await asyncio.sleep(0.25)
        await session.cancel(slow_request.request_id)
        assert (await slow).error == "cancelled"
        assert (await other_viewer).error is None
        subprocess.run([*compose, "restart", "db"], env=environment, check=True, capture_output=True)
        subprocess.run([*compose, "up", "--detach", "--wait"], env=environment, check=True, capture_output=True)
        after_restart = await session.request(
            _request("run", sql="SELECT count(*) FROM demo.orders", rows=RowRequest(start_row=0, end_row=1))
        )
        assert after_restart.error is None, after_restart
        old_page = await session.request(
            _request("rows", page=SnapshotRowRequest(result_id=typed_id, start_row=0, end_row=1))
        )
        assert old_page.error is None, old_page
        assert old_page.result["rows"] == typed.result["block"]["rows"]
        wide = await session.request(
            _request(
                "run",
                owner="numeric-session",
                viewer_key="T123:numeric",
                sql="SELECT 9999999999999999999999999999999999999999::numeric(40,0) AS wide, "
                "9999999999999999999999999999::numeric AS unbounded",
                rows=RowRequest(start_row=0, end_row=1),
            )
        )
        assert wide.error is None, wide
        assert [column["data_type"] for column in wide.result["block"]["columns"]] == ["VARCHAR", "VARCHAR"]
        assert wide.result["block"]["rows"][0] == ["9" * 40, "9" * 28]
        wide_id = QueryRunResult.model_validate(wide.result).result_id
        wide_parquet = await session.request(
            _request(
                "export",
                owner="numeric-session",
                viewer_key="T123:numeric",
                export=SnapshotExportRequest(result_id=wide_id),
                format="parquet",
            )
        )
        assert wide_parquet.error is None, wide_parquet
        wide_path = root / "wide.parquet"
        wide_path.write_bytes(SnapshotExportResult.model_validate(wide_parquet.result).content)
        with duckdb.connect() as reader:
            wide_record = reader.execute("SELECT wide, unbounded FROM read_parquet(?)", [str(wide_path)]).fetchone()
        assert wide_record == ("9" * 40, "9" * 28)
        subprocess.run(
            [*compose, "exec", "--no-TTY", "db", "psql", "--username=postgres", "--dbname=rowside_demo"],
            env=environment,
            input=b"UPDATE demo.orders SET notes = repeat('x', 3000);\n",
            check=True,
            capture_output=True,
        )
        large_export = await session.request(
            _request(
                "run",
                sql="SELECT notes AS payload FROM demo.orders",
                rows=RowRequest(start_row=0, end_row=1),
            )
        )
        assert large_export.error is None, large_export
        large_id = QueryRunResult.model_validate(large_export.result).result_id
        csv = await session.request(_request("export", export=SnapshotExportRequest(result_id=large_id), format="csv"))
        assert csv.error == "result_too_large"
    finally:
        await session.close()


async def _exercise_api(resource: DatabaseResource, root: Path) -> None:
    # The disposable network has a unique name; production profiles retain the fixed local-demo exception.
    registry = DatabaseResourceRegistry.model_construct(resources=(resource,))
    database_supervisor = DatabaseWorkerSupervisor(registry, root=root)
    file_supervisor = WorkerSupervisor(root / "private-files")
    private = create_supervisor_app(file_supervisor, api_token="t" * 32, database_supervisor=database_supervisor)
    private_client = DatabaseSupervisorClient(
        "http://127.0.0.1:8010", api_token="t" * 32, transport=httpx2.ASGITransport(app=private)
    )
    sessions = ViewerSessions(b"k" * 32)
    bearer = sessions.exchange(sessions.issue_launch(DatabaseViewerScope(team_id="T123", user_id="U123"))).token
    other = sessions.exchange(sessions.issue_launch(DatabaseViewerScope(team_id="T123", user_id="U123"))).token
    hosted = FastAPI()
    hosted.include_router(create_database_query_router(sessions, registry, private_client))
    try:
        async with httpx2.AsyncClient(transport=httpx2.ASGITransport(app=hosted), base_url="http://test") as client:
            headers = {"Authorization": f"Bearer {bearer}"}
            catalog = await client.get("/database/integration/catalog", headers=headers)
            assert catalog.status_code == 200, catalog.text
            assert any(column["table_name"] == "orders" for column in catalog.json()["columns"])
            run = await client.post(
                "/database/query/run",
                headers=headers,
                json={
                    "resource_id": "integration",
                    "sql": "SELECT order_id, amount_usd, status, metadata FROM demo.orders ORDER BY order_id LIMIT 3",
                    "start_row": 0,
                    "end_row": 2,
                },
            )
            assert run.status_code == 200, run.text
            result_id = run.json()["result_id"]
            page = {"resource_id": "integration", "result_id": result_id, "start_row": 1, "end_row": 3}
            rows = await client.post("/database/query/rows", headers=headers, json=page)
            assert rows.status_code == 200, rows.text
            assert len(rows.json()["rows"]) == 2
            sorted_rows = await client.post(
                "/database/query/rows",
                headers=headers,
                json={
                    "resource_id": "integration",
                    "result_id": result_id,
                    "start_row": 0,
                    "end_row": 3,
                    "sorts": [{"column": "order_id", "direction": "desc"}],
                },
            )
            assert sorted_rows.status_code == 200, sorted_rows.text
            assert [row[0] for row in sorted_rows.json()["rows"]] == [10003, 10002, 10001]
            json_page = await client.post("/database/query/json", headers=headers, json=page)
            assert json_page.status_code == 200, json_page.text
            assert len(json_page.json()["records"]) == 2
            assert isinstance(json.loads(json_page.json()["records"][0])["metadata"], dict)
            values = await client.post(
                "/database/query/values",
                headers=headers,
                json={"resource_id": "integration", "result_id": result_id, "column": "status"},
            )
            assert values.status_code == 200, values.text
            assert values.json()["kind"] == "values"
            export = await client.post(
                "/database/query/export/csv",
                headers=headers,
                json={"resource_id": "integration", "result_id": result_id},
            )
            assert export.status_code == 200, export.text
            download = await client.get(export.json()["download_path"])
            assert download.status_code == 200
            assert "amount_usd" in download.text
            again = await client.get(export.json()["download_path"])
            assert again.status_code == 410
            other_page = await client.post(
                "/database/query/rows", headers={"Authorization": f"Bearer {other}"}, json=page
            )
            assert other_page.status_code == 410
    finally:
        await private_client.aclose()
        await database_supervisor.close_all()
        await file_supervisor.close_all()


def _request(operation: str, **payload: object) -> DatabaseWorkerRequest:
    return DatabaseWorkerRequest.model_validate(
        {"request_id": uuid4().hex, "owner": "session-a", "viewer_key": "T123:U123", "operation": operation, **payload}
    )


def _probe_worker_network(network_name: str) -> None:
    """Check source reachability and blocked routes using the real worker image."""
    program = """
import socket
with socket.create_connection(('db', 5432), timeout=2):
    pass
try:
    socket.getaddrinfo('example.com', 443)
except OSError:
    pass
else:
    raise SystemExit('External DNS unexpectedly resolved')
for host, port in [('1.1.1.1', 443), ('host.docker.internal', 8000)]:
    try:
        with socket.create_connection((host, port), timeout=1):
            raise SystemExit('Worker reached an unapproved destination')
    except OSError:
        pass
with open('/proc/net/route') as routes:
    assert all(line.split()[1] != '00000000' for line in list(routes)[1:])
"""
    subprocess.run(
        [
            "docker",
            "run",
            "--rm",
            "--network",
            network_name,
            "--read-only",
            "--cap-drop",
            "ALL",
            "--security-opt",
            "no-new-privileges",
            "--entrypoint",
            "/app/.pixi/envs/default/bin/python",
            "rowside-pg-worker:local",
            "-c",
            program,
        ],
        check=True,
        capture_output=True,
    )


def _compare_cursor_memory(network_name: str, reader_password: str) -> None:
    """Measure whole-result buffering against one server-cursor batch."""
    program = """
import json, resource, sys
import psycopg
password = sys.stdin.readline().strip()
mode = sys.argv[1]
connection = psycopg.connect(
    host='db', dbname='rowside_demo', user='rowside_reader', password=password, autocommit=True
)
query = "SELECT repeat('x', 1024) FROM generate_series(1, 50000)"
if mode == 'client':
    with connection.cursor() as cursor:
        cursor.execute(query)
        rows = cursor.fetchmany(32)
else:
    with connection.transaction():
        with connection.cursor(name='memory_probe') as cursor:
            cursor.execute(query)
            rows = cursor.fetchmany(32)
print(json.dumps({'rss_kib': resource.getrusage(resource.RUSAGE_SELF).ru_maxrss, 'rows': len(rows)}))
"""
    peaks: dict[str, int] = {}
    for mode in ("client", "server"):
        result = subprocess.run(
            [
                "docker",
                "run",
                "--rm",
                "--interactive",
                "--network",
                network_name,
                "--memory",
                "256m",
                "--memory-swap",
                "256m",
                "--read-only",
                "--cap-drop",
                "ALL",
                "--security-opt",
                "no-new-privileges",
                "--entrypoint",
                "/app/.pixi/envs/default/bin/python",
                "rowside-pg-worker:local",
                "-c",
                program,
                mode,
            ],
            input=(reader_password + "\n").encode(),
            check=True,
            capture_output=True,
        )
        measurement = json.loads(result.stdout)
        assert measurement["rows"] == 32
        peaks[mode] = measurement["rss_kib"]
    print(f"Cursor peak RSS: client {peaks['client']} KiB; server {peaks['server']} KiB")
    assert peaks["client"] > peaks["server"] + 20_000
