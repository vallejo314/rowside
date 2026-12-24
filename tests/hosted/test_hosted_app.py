"""Check that hosted OAuth and viewer sessions use the same user's Slack grant."""

import logging
from pathlib import Path
from threading import Event
from time import time
from typing import Any, cast
from unittest.mock import AsyncMock
from urllib.parse import parse_qs, urlsplit

import pytest
from fastapi.testclient import TestClient
from pydantic import SecretStr
from slack_sdk.signature import SignatureVerifier
from slack_sdk.web.async_client import AsyncWebClient

from rowside.domain.export import ExportFormat
from rowside.domain.query_request import QueryRowRequest
from rowside.domain.query_session import (
    QueryApplyRequest,
    QueryApplyResult,
    QueryRunResult,
    SnapshotExportRequest,
    SnapshotExportResult,
    SnapshotJsonPage,
    SnapshotRowRequest,
    SnapshotValuesRequest,
)
from rowside.domain.row_block import RowBlock
from rowside.domain.schema import Column, ResultSchema
from rowside.domain.source_reader import CsvReader, FileReader, JsonReader, ParquetReader
from rowside.domain.string_filter import TooManyValues, ValueOptionsResult
from rowside.domain.workbook import (
    WorkbookCatalog,
    WorkbookDataset,
    WorkbookInspection,
    WorkbookPreview,
    WorkbookPreviewRequest,
    WorkbookSelection,
)
from rowside.hosted.app import create_hosted_app
from rowside.hosted.request_limits import MAX_SESSION_BODY_BYTES
from tests.factories.hosted_config import HostedPilotConfigFactory
from tests.factories.slack_file import SlackFileMetadataFactory
from tests.factories.work_object import WorkObjectOpenFactory, work_object_event_body


class _FakeSupervisor:
    def __init__(self, root: Path, expected_bytes: bytes, expected_reader: FileReader) -> None:
        self.root = root
        self.expected_bytes = expected_bytes
        self.expected_reader = expected_reader
        self.opened_count = 0
        self.closed_sessions: list[str] = []
        self.client_closed = False
        self.source: Path | None = None

    async def open(self, source_key: str, reader: FileReader) -> str:
        assert reader == self.expected_reader
        self.opened_count += 1
        self.source = self.root / source_key / "source"
        assert self.source.read_bytes() == self.expected_bytes
        return "a" * 32

    async def fetch_schema(self, session_id: str, *, dataset_id: str | None = None) -> ResultSchema:
        assert session_id == "a" * 32
        return ResultSchema(columns=(Column(name="value", data_type="BIGINT"),))

    async def workbook_catalog(self, session_id: str) -> WorkbookCatalog:
        raise AssertionError("This fixture is not an Excel workbook")

    async def workbook_preview(self, session_id: str, request: WorkbookPreviewRequest) -> WorkbookPreview:
        raise AssertionError("This fixture is not an Excel workbook")

    async def workbook_inspect(self, session_id: str, request: WorkbookSelection) -> WorkbookInspection:
        raise AssertionError("This fixture is not an Excel workbook")

    async def workbook_import(self, session_id: str, request: WorkbookSelection) -> WorkbookDataset:
        raise AssertionError("This fixture is not an Excel workbook")

    async def apply_query(self, session_id: str, request: QueryApplyRequest) -> QueryApplyResult:
        assert session_id == "a" * 32
        return QueryApplyResult(result_id="0" * 32, block=_block())

    async def run_query(self, session_id: str, request: QueryRowRequest) -> QueryRunResult:
        assert session_id == "a" * 32
        assert request.sql == "SELECT 1 AS value"
        return QueryRunResult(result_id="0" * 32, block=_block())

    async def fetch_query_rows(self, session_id: str, request: SnapshotRowRequest) -> RowBlock:
        return _block()

    async def fetch_query_json(self, session_id: str, request: SnapshotRowRequest) -> SnapshotJsonPage:
        return SnapshotJsonPage(records=('{"value":1}',), start_row=request.start_row, end_of_result=True)

    async def fetch_query_export(
        self, session_id: str, format: ExportFormat, request: SnapshotExportRequest
    ) -> SnapshotExportResult:
        assert request.result_id == "0" * 32
        assert request.sorts[0].column == "value"
        content = b"value\r\n1\r\n" if format == "csv" else b"PAR1fakePAR1"
        return SnapshotExportResult.from_bytes(content)

    async def fetch_query_values(self, session_id: str, request: SnapshotValuesRequest) -> ValueOptionsResult:
        return TooManyValues()

    async def close(self, session_id: str) -> None:
        assert session_id == "a" * 32
        assert self.source is not None
        self.closed_sessions.append(session_id)

    async def aclose(self) -> None:
        self.client_closed = True


@pytest.mark.parametrize(
    ("filename", "file_bytes", "reader"),
    [
        ("orders.parquet", b"PAR1examplePAR1", ParquetReader()),
        ("orders.csv", b"id,status\n1,A\n", CsvReader()),
        ("orders.json", b'[{"id":1}]', JsonReader()),
        ("orders.jsonl", b'{"id":1}\n', JsonReader(layout="newline_delimited")),
    ],
)
def test_oauth_click_and_ticket_exchange_share_one_user_scope(
    tmp_path: Path, caplog: pytest.LogCaptureFixture, filename: str, file_bytes: bytes, reader: FileReader
) -> None:
    config = HostedPilotConfigFactory.build(
        team_id="T123",
        bot_token=SecretStr("xoxb-test"),
        signing_secret=SecretStr("test signing secret"),
        viewer_origin="https://viewer.example.com",
        oauth_database=tmp_path / "oauth.sqlite3",
        private_file_root=tmp_path / "private",
        state_directory=tmp_path / "viewer-state",
    )
    oauth = AsyncMock(spec=AsyncWebClient)
    oauth.oauth_v2_access.return_value = {
        "ok": True,
        "app_id": "A123",
        "team": {"id": "T123"},
        "authed_user": {"id": "U123", "scope": "files:read", "access_token": "xoxp-test", "token_type": "user"},
    }
    bot = AsyncMock(spec=AsyncWebClient)
    presented = Event()

    async def record_details(_method: str, **_kwargs: Any) -> dict[str, bool]:
        presented.set()
        return {"ok": True}

    bot.api_call.side_effect = record_details
    user = AsyncMock(spec=AsyncWebClient)
    user.auth_test.return_value = {"team_id": "T123", "user_id": "U123"}
    user.files_info.return_value = {
        "file": SlackFileMetadataFactory.build(
            id="F123",
            name=filename,
            size=len(file_bytes),
            url_private_download=f"https://files.slack.com/files-pri/T123-F123/download/{filename}",
        )
    }

    def user_client_for(token: str) -> AsyncWebClient:
        assert token == "xoxp-test"
        return cast(AsyncWebClient, user)

    expected_reader = reader

    async def download(url: str, destination: Path, *, token: str, size_bytes: int, reader: FileReader) -> Path:
        assert url == user.files_info.return_value["file"]["url_private_download"]
        assert (token, size_bytes) == ("xoxp-test", len(file_bytes))
        assert reader == expected_reader
        destination.write_bytes(file_bytes)
        return destination

    supervisor = _FakeSupervisor(config.private_file_root, file_bytes, reader)
    frontend_dist = tmp_path / "dist"
    (frontend_dist / "assets").mkdir(parents=True)
    (frontend_dist / "index.html").write_text("<html>viewer</html>", encoding="utf-8")
    app = create_hosted_app(
        config,
        oauth_client=cast(AsyncWebClient, oauth),
        bot_client=cast(AsyncWebClient, bot),
        user_client_factory=user_client_for,
        supervisor_client=supervisor,
        download=download,
        frontend_dist=frontend_dist,
    )
    verifier = SignatureVerifier("test signing secret")
    click = _work_object_event()
    headers = _signed_headers(verifier, click)

    with (
        caplog.at_level(logging.INFO, logger="rowside.hosted.app"),
        caplog.at_level(logging.INFO, logger="rowside.hosted.query_api"),
        TestClient(app, base_url="https://viewer.example.com") as client,
    ):
        before_auth = client.post("/slack/events", content=click, headers=headers)
        assert before_auth.status_code == 200
        assert presented.wait(2)
        auth_prompt = bot.api_call.await_args.kwargs["json"]
        assert auth_prompt["user_auth_required"] is True
        assert auth_prompt["user_auth_url"] == "https://viewer.example.com/slack/install?team=T123"
        user.auth_test.assert_not_awaited()

        presented.clear()
        bot.api_call.reset_mock()
        start = client.get(urlsplit(auth_prompt["user_auth_url"]).path + "?team=T123", follow_redirects=False)
        state = parse_qs(urlsplit(start.headers["location"]).query)["state"][0]
        callback = client.get(
            "/slack/oauth_redirect", params={"state": state, "code": "oauth-code"}, follow_redirects=False
        )
        assert callback.status_code == 303

        after_auth = client.post("/slack/events", content=click, headers=headers)
        assert after_auth.status_code == 200
        assert presented.wait(2)
        details = bot.api_call.await_args.kwargs["json"]
        preview_url = details["metadata"]["entity_payload"]["attributes"]["full_size_preview"]["preview_url"]
        ticket = parse_qs(urlsplit(preview_url).query)["ticket"][0]
        embed = client.get("/embed/viewer", params={"ticket": ticket})
        preflight = client.options(
            "/api/viewer/session",
            headers={
                "Origin": "null",
                "Access-Control-Request-Method": "POST",
                "Access-Control-Request-Headers": "content-type",
            },
        )
        assert preflight.status_code == 200
        assert preflight.headers["access-control-allow-origin"] == "null"
        assert "access-control-allow-credentials" not in preflight.headers
        oversized_launch = client.post(
            "/api/viewer/session",
            content=b"x" * (MAX_SESSION_BODY_BYTES + 1),
            headers={"Content-Type": "application/json", "Origin": "null"},
        )
        assert oversized_launch.status_code == 413
        assert oversized_launch.headers["cache-control"] == "no-store"
        assert oversized_launch.headers["access-control-allow-origin"] == "null"
        exchange = client.post("/api/viewer/session", json={"ticket": ticket})
        assert exchange.status_code == 200
        token = exchange.json()["token"]
        scope = client.get("/api/viewer/session", headers={"Authorization": f"Bearer {token}"})
        replay = client.post("/api/viewer/session", json={"ticket": ticket})
        bearer = {"Authorization": f"Bearer {token}"}
        assert client.get("/api/viewer/schema").status_code == 401
        assert (
            client.post(
                "/api/viewer/query/json", json={"result_id": "0" * 32, "start_row": 0, "end_row": 1}
            ).status_code
            == 401
        )
        assert client.post("/api/viewer/query/export/csv", json={"result_id": "0" * 32}).status_code == 401
        source = client.get("/api/viewer/source", headers=bearer)
        schema = client.get("/api/viewer/schema", headers=bearer)
        query = client.post(
            "/api/viewer/query/run",
            headers=bearer,
            json={"sql": "SELECT 1 AS value", "start_row": 0, "end_row": 1},
        )
        json_page = client.post(
            "/api/viewer/query/json",
            headers=bearer,
            json={"result_id": "0" * 32, "start_row": 0, "end_row": 1},
        )
        csv_export = client.post(
            "/api/viewer/query/export/csv",
            headers=bearer,
            json={"result_id": "0" * 32, "sorts": [{"column": "value", "direction": "desc"}]},
        )
        csv_download_path = csv_export.json()["download_path"]
        csv_download = client.get(csv_download_path)
        csv_reused = client.get(csv_download_path)
        parquet_export = client.post(
            "/api/viewer/query/export/parquet",
            headers=bearer,
            json={"result_id": "0" * 32, "sorts": [{"column": "value", "direction": "desc"}]},
        )
        parquet_download_path = parquet_export.json()["download_path"]
        wrong_format = client.get(parquet_download_path.replace("/parquet/", "/csv/"))
        parquet_download = client.get(parquet_download_path)
        parquet_reused = client.get(parquet_download_path)
        pending_export = client.post(
            "/api/viewer/query/export/csv",
            headers=bearer,
            json={"result_id": "0" * 32, "sorts": [{"column": "value", "direction": "desc"}]},
        )
        rerun = client.post(
            "/api/viewer/query/run",
            headers=bearer,
            json={"sql": "SELECT 1 AS value", "start_row": 0, "end_row": 1},
        )
        invalidated = client.get(pending_export.json()["download_path"])

    assert scope.json() == {"team_id": "T123", "user_id": "U123", "file_id": "F123"}
    assert replay.status_code == 401
    assert embed.status_code == 200
    assert source.json() == {
        "filename": filename,
        "size_bytes": len(file_bytes),
        "reader": reader.model_dump(mode="json"),
    }
    assert schema.json()["columns"] == [{"name": "value", "data_type": "BIGINT"}]
    assert query.json()["result_id"] == "0" * 32
    assert json_page.json() == {"records": ['{"value":1}'], "start_row": 0, "end_of_result": True}
    assert csv_export.status_code == 200
    assert csv_download_path.startswith("/api/viewer/query/download/csv/")
    assert csv_download.content == b"value\r\n1\r\n"
    assert csv_download.headers["content-disposition"] == 'attachment; filename="query-result.csv"'
    assert csv_download.headers["cache-control"] == "no-store"
    assert csv_reused.status_code == 410
    assert parquet_export.status_code == 200
    assert parquet_download_path.startswith("/api/viewer/query/download/parquet/")
    assert wrong_format.status_code == 410
    assert parquet_download.content == b"PAR1fakePAR1"
    assert parquet_download.headers["content-type"] == "application/vnd.apache.parquet"
    assert parquet_download.headers["content-disposition"] == 'attachment; filename="query-result.parquet"'
    assert parquet_reused.status_code == 410
    assert rerun.status_code == 200
    assert invalidated.status_code == 410
    assert supervisor.opened_count == 1
    assert supervisor.closed_sessions == ["a" * 32]
    assert supervisor.client_closed
    assert supervisor.source is not None
    assert not supervisor.source.exists()
    assert not supervisor.source.parent.exists()
    assert user.auth_test.await_count == 2
    assert user.files_info.await_count == 2
    assert "test-client-secret" not in repr(config)
    assert "xoxb-test" not in repr(config)
    assert "viewer_http route=embed method=GET status=200" in caplog.text
    assert "viewer_http route=session method=POST status=200" in caplog.text
    assert "viewer_http route=csv_export method=POST status=200" in caplog.text
    assert "viewer_http route=csv_download method=GET status=200" in caplog.text
    assert "viewer_http route=parquet_export method=POST status=200" in caplog.text
    assert "viewer_http route=parquet_download method=GET status=200" in caplog.text
    assert "viewer_query_ready result_id=" in caplog.text
    assert "csv_export_ready result_id=" in caplog.text
    assert "csv_download_complete result_id=" in caplog.text
    assert "parquet_export_ready result_id=" in caplog.text
    assert "parquet_download_complete result_id=" in caplog.text
    assert csv_download_path.split("/")[-1] not in caplog.text
    assert ticket not in caplog.text
    assert token not in caplog.text


@pytest.mark.parametrize("with_frontend", [False, True], ids=["api-only", "with-frontend"])
def test_healthz_and_landing_page_work_without_authentication_or_secrets(tmp_path: Path, with_frontend: bool) -> None:
    config = HostedPilotConfigFactory.build(
        team_id="T123",
        bot_token=SecretStr("xoxb-secret-token"),
        signing_secret=SecretStr("top-secret-signing"),
        oauth_database=tmp_path / "oauth.sqlite3",
        private_file_root=tmp_path / "private",
        state_directory=tmp_path / "viewer-state",
    )
    frontend_dist: Path | None = None
    if with_frontend:
        frontend_dist = tmp_path / "dist"
        (frontend_dist / "assets").mkdir(parents=True)
        (frontend_dist / "index.html").write_text("<html>viewer</html>", encoding="utf-8")
    app = create_hosted_app(config, frontend_dist=frontend_dist)

    with TestClient(app, base_url="https://viewer.example.com") as client:
        health = client.get("/healthz")
        landing = client.get("/")

    assert health.status_code == 200
    assert health.json() == {"status": "ok"}
    assert health.headers["cache-control"] == "no-store"

    assert landing.status_code == 200
    assert landing.headers["content-type"].startswith("text/html")
    assert landing.headers["cache-control"] == "no-store"
    assert landing.headers["referrer-policy"] == "no-referrer"
    assert landing.headers["x-content-type-options"] == "nosniff"
    csp = landing.headers["content-security-policy"]
    assert "default-src 'none'" in csp
    assert "frame-ancestors 'none'" in csp
    assert "Rowside" in landing.text
    assert "Slack" in landing.text
    for forbidden in ("T123", "xoxb-secret-token", "top-secret-signing"):
        assert forbidden not in landing.text
        assert forbidden not in health.text


def _work_object_event() -> bytes:
    return work_object_event_body(WorkObjectOpenFactory.build(entity_id="F123"))


def _signed_headers(verifier: SignatureVerifier, body: bytes) -> dict[str, str]:
    timestamp = str(int(time()))
    signature = verifier.generate_signature(timestamp=timestamp, body=body)
    assert signature is not None
    return {"X-Slack-Request-Timestamp": timestamp, "X-Slack-Signature": signature}


def _block() -> RowBlock:
    return RowBlock(columns=(Column(name="value", data_type="BIGINT"),), rows=((1,),), start_row=0, end_of_result=True)
