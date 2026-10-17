"""Check that a viewer-scoped Slack file is prepared and cleaned up."""

import asyncio
from pathlib import Path
from typing import cast
from unittest.mock import AsyncMock

import pytest
from slack_sdk.web.async_client import AsyncWebClient

from slack_parquet_viewer.domain.source_reader import CsvReader, FileReader, ParquetReader
from slack_parquet_viewer.domain.viewer_scope import ViewerScope
from slack_parquet_viewer.hosted.file_source import MissingSlackUserToken, SlackFileDownload, SlackFilePreparer
from slack_parquet_viewer.slack.file_access import SlackFileAccessDenied
from slack_parquet_viewer.slack.file_download import SlackFileDownloadError


def test_prepares_only_the_file_visible_to_the_viewer_and_removes_it(tmp_path: Path) -> None:
    user = _user_client()
    downloads: list[tuple[str, str, int]] = []

    async def download(url: str, destination: Path, *, token: str, size_bytes: int, reader: FileReader) -> Path:
        assert reader == ParquetReader()
        downloads.append((url, token, size_bytes))
        destination.write_bytes(b"PAR1examplePAR1")
        return destination

    preparer = _preparer(tmp_path, user, download=download)
    scope = ViewerScope(team_id="T123", user_id="U123", file_id="F123")

    prepared = asyncio.run(preparer.prepare(scope))

    assert prepared.scope == scope
    assert prepared.filename == "orders.parquet"
    assert prepared.reader == ParquetReader()
    assert prepared.path.name == "source"
    assert prepared.path.parent.parent == tmp_path.resolve()
    assert prepared.path.read_bytes() == b"PAR1examplePAR1"
    assert downloads == [("https://files.slack.com/files-pri/T123-F123/download/orders.parquet", "xoxp-test", 15)]
    assert str(prepared.path) not in repr(prepared)
    user.auth_test.assert_awaited_once()
    user.files_info.assert_awaited_once_with(file="F123")

    prepared.remove()
    assert not prepared.path.parent.exists()


def test_missing_user_grant_does_not_contact_slack_or_write_a_file(tmp_path: Path) -> None:
    user = _user_client()

    async def no_token(_team: str, _user: str) -> None:
        return None

    preparer = SlackFilePreparer(
        tmp_path,
        user_token_for=no_token,
        user_client_factory=lambda _token: cast(AsyncWebClient, user),
    )

    with pytest.raises(MissingSlackUserToken):
        asyncio.run(preparer.prepare(ViewerScope(team_id="T123", user_id="U123", file_id="F123")))

    user.auth_test.assert_not_awaited()
    assert list(tmp_path.iterdir()) == []


def test_wrong_user_token_stops_before_download(tmp_path: Path) -> None:
    user = _user_client()
    user.auth_test.return_value = {"team_id": "T123", "user_id": "U999"}
    download = AsyncMock()
    preparer = _preparer(tmp_path, user, download=download)

    with pytest.raises(SlackFileAccessDenied):
        asyncio.run(preparer.prepare(ViewerScope(team_id="T123", user_id="U123", file_id="F123")))

    user.files_info.assert_not_awaited()
    download.assert_not_awaited()
    assert list(tmp_path.iterdir()) == []


def test_failed_transfer_removes_partial_source(tmp_path: Path) -> None:
    user = _user_client()

    async def fail_download(url: str, destination: Path, *, token: str, size_bytes: int, reader: FileReader) -> Path:
        destination.write_bytes(b"partial")
        raise SlackFileDownloadError("Incomplete Slack file")

    preparer = _preparer(tmp_path, user, download=fail_download)

    with pytest.raises(SlackFileDownloadError):
        asyncio.run(preparer.prepare(ViewerScope(team_id="T123", user_id="U123", file_id="F123")))

    assert list(tmp_path.iterdir()) == []


def test_csv_source_keeps_its_format_outside_the_private_path(tmp_path: Path) -> None:
    user = _user_client()
    user.files_info.return_value["file"]["name"] = "orders.csv"

    async def download(url: str, destination: Path, *, token: str, size_bytes: int, reader: FileReader) -> Path:
        assert reader == CsvReader()
        destination.write_text("id,status\n1,A\n", encoding="utf-8")
        return destination

    prepared = asyncio.run(
        _preparer(tmp_path, user, download=download).prepare(
            ViewerScope(team_id="T123", user_id="U123", file_id="F123")
        )
    )

    assert prepared.reader == CsvReader()
    assert prepared.path.name == "source"
    prepared.remove()


def _preparer(tmp_path: Path, user: AsyncMock, *, download: SlackFileDownload) -> SlackFilePreparer:
    async def token_for(team: str, user_id: str) -> str:
        assert (team, user_id) == ("T123", "U123")
        return "xoxp-test"

    return SlackFilePreparer(
        tmp_path,
        user_token_for=token_for,
        user_client_factory=lambda _token: cast(AsyncWebClient, user),
        download=download,
    )


def _user_client() -> AsyncMock:
    client = AsyncMock(spec=AsyncWebClient)
    client.auth_test.return_value = {"team_id": "T123", "user_id": "U123"}
    client.files_info.return_value = {
        "file": {
            "id": "F123",
            "name": "orders.parquet",
            "size": 15,
            "file_access": "visible",
            "is_external": False,
            "url_private_download": "https://files.slack.com/files-pri/T123-F123/download/orders.parquet",
        }
    }
    return client
