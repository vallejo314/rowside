"""Exercise demo API schema reads and worker reuse."""

import csv
import io
import json
import subprocess
from collections.abc import Iterator
from pathlib import Path
from unittest.mock import AsyncMock
from xml.etree import ElementTree as ET
from zipfile import ZipFile

import duckdb
import pytest
from fastapi.testclient import TestClient

from rowside.demo.fixtures.orders import write_example_parquet
from rowside.demo.web.server import create_app
from rowside.demo.web.session_manager import DemoSessionManager
from rowside.domain.excel_export import ExcelExportError, ExcelExportReason
from rowside.domain.query_session import QueryRunResult, SnapshotExportResult
from rowside.domain.schema import ResultSchema
from rowside.domain.worker_limits import MIB, WorkerLimits
from rowside.worker.container.runner import ContainerWorkerSession
from rowside.worker.errors import WorkerOutputTooLargeError, WorkerProcessError, WorkerTimeoutError
from tests.factories.row_block import EmptyRowBlockFactory


@pytest.fixture
def client(tmp_path: Path) -> Iterator[TestClient]:
    path = write_example_parquet(tmp_path / "example-orders.parquet")
    with TestClient(create_app(path, state_directory=tmp_path / "state")) as example_client:
        yield example_client


def test_http_requests_reuse_and_close_one_worker(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    path = write_example_parquet(tmp_path / "orders.parquet")
    sessions: list[ContainerWorkerSession] = []
    original_start = ContainerWorkerSession.start

    async def track_start(session: ContainerWorkerSession) -> ContainerWorkerSession:
        opened = await original_start(session)
        sessions.append(opened)
        return opened

    monkeypatch.setattr(ContainerWorkerSession, "start", track_start)
    with TestClient(create_app(path, state_directory=tmp_path / "state")) as client:
        assert client.get("/api/example/schema").status_code == 200
        run = client.post("/api/example/query/run", json={"sql": "SELECT * FROM data", "start_row": 0, "end_row": 1})
        assert run.status_code == 200
        for start_row in (0, 1):
            assert (
                client.post(
                    "/api/example/query/rows",
                    json={"result_id": run.json()["result_id"], "start_row": start_row, "end_row": start_row + 1},
                ).status_code
                == 200
            )
        json_response = client.post(
            "/api/example/query/json",
            json={"result_id": run.json()["result_id"], "start_row": 0, "end_row": 1},
        )
        assert json_response.status_code == 200
        assert json.loads(json_response.json()["records"][0])["id"] == 1
        csv_response = client.post(
            "/api/example/query/export/csv",
            json={"result_id": run.json()["result_id"], "sorts": [{"column": "id", "direction": "desc"}]},
        )
        assert csv_response.status_code == 200
        csv_download = client.get(csv_response.json()["download_path"])
        assert csv_download.status_code == 200
        exported_rows = list(csv.reader(io.StringIO(csv_download.text, newline="")))
        assert len(exported_rows) == 401
        assert exported_rows[0] == [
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
        assert exported_rows[1][0] == "400"
        assert exported_rows[-1][0] == "1"
        parquet_response = client.post(
            "/api/example/query/export/parquet",
            json={"result_id": run.json()["result_id"], "sorts": [{"column": "id", "direction": "desc"}]},
        )
        assert parquet_response.status_code == 200
        parquet_download = client.get(parquet_response.json()["download_path"])
        assert parquet_download.headers["content-type"] == "application/vnd.apache.parquet"
        downloaded = tmp_path / "query-result.parquet"
        downloaded.write_bytes(parquet_download.content)
        with duckdb.connect(":memory:") as reader:
            parquet_rows = reader.read_parquet(str(downloaded)).fetchall()
        assert len(parquet_rows) == 400
        assert parquet_rows[0][0] == 400
        assert parquet_rows[-1][0] == 1
        xlsx_response = client.post(
            "/api/example/query/export/xlsx",
            json={"result_id": run.json()["result_id"], "sorts": [{"column": "id", "direction": "desc"}]},
        )
        assert xlsx_response.status_code == 200
        xlsx_link = xlsx_response.json()["download_path"]
        xlsx_download = client.get(xlsx_link)
        assert xlsx_download.headers["content-type"] == (
            "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet"
        )
        assert xlsx_download.headers["content-disposition"] == 'attachment; filename="query-result.xlsx"'
        ns = {"s": "http://schemas.openxmlformats.org/spreadsheetml/2006/main"}
        with ZipFile(io.BytesIO(xlsx_download.content)) as workbook:
            table = ET.fromstring(workbook.read("xl/tables/table1.xml"))
            assert table.attrib["ref"] == "A1:L401"
            sheet = ET.fromstring(workbook.read("xl/worksheets/sheet1.xml"))
            cells = {cell.attrib["r"]: cell for cell in sheet.findall("s:sheetData/s:row/s:c", ns)}
            assert cells["A2"].findtext("s:v", namespaces=ns) == "400"
            assert cells["A401"].findtext("s:v", namespaces=ns) == "1"
        assert client.get(xlsx_link).status_code == 410
        values_run = client.post(
            "/api/example/query/run", json={"sql": "SELECT status FROM data", "start_row": 0, "end_row": 1}
        )
        assert values_run.status_code == 200
        assert (
            client.post(
                "/api/example/query/values", json={"result_id": values_run.json()["result_id"], "column": "status"}
            ).status_code
            == 200
        )
        assert len(sessions) == 1
        assert sessions[0].is_running
    assert not sessions[0].is_running
    result = subprocess.run(
        ["docker", "ps", "-a", "--filter", f"name=^{sessions[0].container_name}$", "--format", "{{.Names}}"],
        text=True,
        capture_output=True,
        check=True,
    )
    assert not result.stdout.strip()


def test_parquet_export_quota_returns_413_and_keeps_the_demo_usable(tmp_path: Path) -> None:
    source = write_example_parquet(tmp_path / "orders.parquet")
    with TestClient(
        create_app(source, limits=WorkerLimits(max_export_mib=1), state_directory=tmp_path / "state")
    ) as client:
        run = client.post(
            "/api/example/query/run",
            json={
                "sql": "SELECT i AS id, md5(i::VARCHAR) AS note FROM range(50000) AS t(i)",
                "start_row": 0,
                "end_row": 1,
            },
        )
        assert run.status_code == 200
        export = client.post("/api/example/query/export/parquet", json={"result_id": run.json()["result_id"]})
        assert export.status_code == 413
        assert "1 MiB limit" in export.json()["detail"]
        assert client.get("/api/example/schema").status_code == 200


def test_default_export_limit_allows_a_csv_over_eight_mib(tmp_path: Path) -> None:
    source = write_example_parquet(tmp_path / "orders.parquet")
    with TestClient(create_app(source, state_directory=tmp_path / "state")) as client:
        run = client.post(
            "/api/example/query/run",
            json={
                "sql": "SELECT i AS id, repeat(md5(i::VARCHAR), 3) AS note FROM range(100000) AS t(i)",
                "start_row": 0,
                "end_row": 1,
            },
        )
        assert run.status_code == 200
        export = client.post("/api/example/query/export/csv", json={"result_id": run.json()["result_id"]})
        assert export.status_code == 200
        downloaded = client.get(export.json()["download_path"])
        assert downloaded.status_code == 200
        assert 8 * MIB < len(downloaded.content) < 32 * MIB
        assert downloaded.content.startswith(b'"id","note"\r\n')


def test_schema_accepts_other_parquet_columns(tmp_path: Path) -> None:
    path = tmp_path / "other.parquet"
    connection = duckdb.connect(":memory:")
    try:
        connection.sql("SELECT 1 AS id, 'Alpha' AS name").write_parquet(str(path))
    finally:
        connection.close()

    with TestClient(create_app(path, state_directory=tmp_path / "state")) as client:
        response = client.get("/api/example/schema")
        assert response.status_code == 200
        assert [column["name"] for column in response.json()["columns"]] == ["id", "name"]


def test_schema_reads_the_fixture(client: TestClient) -> None:
    schema = client.get("/api/example/schema")
    assert schema.status_code == 200
    assert [(column["name"], column["data_type"]) for column in schema.json()["columns"]] == [
        ("id", "BIGINT"),
        ("status", "VARCHAR"),
        ("amount", "DECIMAL(10,2)"),
        ("created_at", "TIMESTAMP"),
        ("note", "VARCHAR"),
        ("customer_id", "BIGINT"),
        ("customer_name", "VARCHAR"),
        ("region", "VARCHAR"),
        ("sales_channel", "VARCHAR"),
        ("quantity", "BIGINT"),
        ("shipping_cost", "DECIMAL(10,2)"),
        ("priority", "BOOLEAN"),
    ]


def test_slack_file_demo_identifies_and_queries_selected_copy(tmp_path: Path) -> None:
    path = write_example_parquet(tmp_path / "slack-example-orders.parquet")
    with TestClient(create_app(path, source_kind="slack_file", state_directory=tmp_path / "state")) as client:
        assert client.get("/api/example/source").json() == {
            "kind": "slack_file",
            "filename": "example-orders.parquet",
        }
        response = client.post(
            "/api/example/query/run", json={"sql": "SELECT count(*) AS total FROM data", "start_row": 0, "end_row": 1}
        )
        assert response.status_code == 200
        assert response.json()["block"]["rows"] == [[400]]


@pytest.mark.parametrize(
    ("failure", "status_code"),
    [
        (WorkerOutputTooLargeError("too large"), 413),
        (WorkerTimeoutError("too slow"), 504),
        (WorkerProcessError("failed"), 503),
    ],
)
def test_schema_worker_failures_are_mapped_to_http(
    client: TestClient, monkeypatch: pytest.MonkeyPatch, failure: Exception, status_code: int
) -> None:
    async def fail(_self: DemoSessionManager) -> ResultSchema:
        raise failure

    monkeypatch.setattr(DemoSessionManager, "fetch_schema", fail)
    assert client.get("/api/example/schema").status_code == status_code


def test_missing_fixture_reports_how_to_create_it(tmp_path: Path) -> None:
    with TestClient(create_app(tmp_path / "missing.parquet", state_directory=tmp_path / "state")) as client:
        response = client.post(
            "/api/example/query/run", json={"sql": "SELECT * FROM data", "start_row": 0, "end_row": 1}
        )
        assert response.status_code == 503
        assert "setup-demo" in response.json()["detail"]
        assert client.get("/api/example/schema").status_code == 503
        assert (
            client.post("/api/example/query/values", json={"result_id": "0" * 32, "column": "status"}).status_code
            == 503
        )


def test_missing_slack_copy_names_its_download_task(tmp_path: Path) -> None:
    with TestClient(
        create_app(tmp_path / "missing.parquet", source_kind="slack_file", state_directory=tmp_path / "state")
    ) as client:
        response = client.get("/api/example/schema")
        assert response.status_code == 503
        assert "download-example-slack-file" in response.json()["detail"]


@pytest.mark.parametrize("reason", list(ExcelExportReason))
def test_demo_excel_rejection_keeps_public_status_and_message(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, reason: ExcelExportReason
) -> None:
    source = tmp_path / "source"
    source.write_bytes(b"source")
    result = QueryRunResult(result_id="a" * 32, block=EmptyRowBlockFactory.build())
    monkeypatch.setattr(DemoSessionManager, "run_query", AsyncMock(return_value=result))
    monkeypatch.setattr(DemoSessionManager, "fetch_query_export", AsyncMock(side_effect=ExcelExportError(reason)))
    with TestClient(create_app(source, state_directory=tmp_path / "state")) as client:
        assert (
            client.post("/api/example/query/run", json={"sql": "SELECT 1", "start_row": 0, "end_row": 1}).status_code
            == 200
        )
        response = client.post("/api/example/query/export/xlsx", json={"result_id": result.result_id})

    expected = ExcelExportError(reason)
    assert response.status_code == expected.status_code
    assert response.json() == {"detail": str(expected)}


def test_demo_xlsx_download_consumes_its_ticket(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    source = tmp_path / "source"
    source.write_bytes(b"source")
    result = QueryRunResult(result_id="a" * 32, block=EmptyRowBlockFactory.build())
    payload = b"PK-complete-workbook-bytes"
    monkeypatch.setattr(DemoSessionManager, "run_query", AsyncMock(return_value=result))
    monkeypatch.setattr(
        DemoSessionManager, "fetch_query_export", AsyncMock(return_value=SnapshotExportResult.from_bytes(payload))
    )
    with TestClient(create_app(source, state_directory=tmp_path / "state")) as client:
        assert (
            client.post("/api/example/query/run", json={"sql": "SELECT 1", "start_row": 0, "end_row": 1}).status_code
            == 200
        )
        prepared = client.post("/api/example/query/export/xlsx", json={"result_id": result.result_id})
        assert prepared.status_code == 200
        link = prepared.json()["download_path"]
        downloaded = client.get(link)
        assert downloaded.content == payload
        assert downloaded.headers["content-type"] == (
            "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet"
        )
        assert downloaded.headers["content-disposition"] == 'attachment; filename="query-result.xlsx"'
        assert client.get(link).status_code == 410
