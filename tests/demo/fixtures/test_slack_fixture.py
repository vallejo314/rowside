"""Check the bounded local download of the already posted Slack fixture."""

import json
import sys
from pathlib import Path
from unittest.mock import Mock

import pytest

import rowside.demo.fixtures.slack_download as slack_fixture
from rowside.slack import file_download
from tests.factories.slack_file import SlackFileMetadataFactory


def test_downloads_only_the_recorded_parquet_file(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    record_path = _record(tmp_path)
    destination = tmp_path / "data" / "slack-example-orders.parquet"
    body = b"PAR1examplePAR1"
    connection = _fake_slack(monkeypatch, body=body)

    assert slack_fixture.download_example_slack_file(record_path, destination, token="xoxb-test") == destination
    assert destination.read_bytes() == body
    connection.request.assert_called_once_with(
        "GET", "/files-pri/T123-F123/download/example-orders.parquet", headers={"Authorization": "Bearer xoxb-test"}
    )
    connection.close.assert_called_once()


def test_rejects_unexpected_download_host(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    record_path = _record(tmp_path)
    destination = tmp_path / "data" / "slack-example-orders.parquet"
    connection = _fake_slack(monkeypatch, url="https://other.example/file")

    with pytest.raises(RuntimeError, match="unexpected private file URL"):
        slack_fixture.download_example_slack_file(record_path, destination, token="xoxb-test")

    assert not destination.exists()
    connection.request.assert_not_called()


@pytest.mark.parametrize("status,body", [(302, b""), (200, b"PAR1shortPAR1")])
def test_failed_download_preserves_previous_file(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, status: int, body: bytes
) -> None:
    record_path = _record(tmp_path)
    destination = tmp_path / "data" / "slack-example-orders.parquet"
    destination.parent.mkdir()
    destination.write_bytes(b"previous complete file")
    _fake_slack(monkeypatch, body=body, status=status, reported_size=len(body) + 1)

    with pytest.raises(RuntimeError):
        slack_fixture.download_example_slack_file(record_path, destination, token="xoxb-test")

    assert destination.read_bytes() == b"previous complete file"
    assert list(destination.parent.glob(".slack-file-*")) == []


def test_download_command_uses_the_selected_apps_token_and_record_directory(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    profile = tmp_path / "new.env"
    profile.write_text("SLACK_BOT_TOKEN=xoxb-new\nROWSIDE_POST_RECORD_DIRECTORY=.tools/new-app\n", encoding="utf-8")
    monkeypatch.chdir(tmp_path)
    monkeypatch.setenv("SLACK_BOT_TOKEN", "xoxb-old")
    monkeypatch.setattr(sys, "argv", ["download-example-slack-file", "--env-file", str(profile)])
    calls: list[tuple[Path, str]] = []

    def download(record_path: Path, destination: Path, *, token: str) -> Path:
        calls.append((record_path, token))
        return destination

    monkeypatch.setattr(slack_fixture, "download_example_slack_file", download)

    slack_fixture.main()

    assert calls == [(tmp_path / ".tools/new-app/example-parquet-upload.json", "xoxb-new")]


def _record(tmp_path: Path) -> Path:
    path = tmp_path / "example-parquet-upload.json"
    path.write_text(json.dumps({"file_id": "F123"}), encoding="utf-8")
    return path


def _fake_slack(
    monkeypatch: pytest.MonkeyPatch,
    *,
    url: str = "https://files.slack.com/files-pri/T123-F123/download/example-orders.parquet",
    body: bytes = b"PAR1examplePAR1",
    status: int = 200,
    reported_size: int | None = None,
) -> Mock:
    client = Mock()
    client.files_info.return_value = {
        "file": SlackFileMetadataFactory.build(
            id="F123",
            name="example-orders.parquet",
            size=len(body) if reported_size is None else reported_size,
            url_private_download=url,
        )
    }
    monkeypatch.setattr(slack_fixture, "WebClient", lambda token: client)
    response = Mock(status=status)
    response.read1.side_effect = [body, b""]
    connection = Mock()
    connection.getresponse.return_value = response
    monkeypatch.setattr(file_download, "HTTPSConnection", lambda host, timeout: connection)
    return connection
