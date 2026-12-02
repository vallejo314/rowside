"""Check that a viewer-scoped Slack file is prepared and cleaned up."""

import asyncio
from pathlib import Path
from threading import Event
from typing import cast
from unittest.mock import AsyncMock

import pytest
from slack_sdk.web.async_client import AsyncWebClient

from rowside.domain.source_reader import CsvReader, FileReader, ParquetReader
from rowside.domain.viewer_scope import ViewerScope
from rowside.hosted.file_source import MissingSlackUserTokenError, SlackFileDownload, SlackFilePreparer
from rowside.slack import file_download
from rowside.slack.file_access import SlackFileAccessDeniedError
from rowside.slack.file_download import SlackFileDownloadError
from rowside.worker.supervisor.manager import DEFAULT_ORPHAN_FILE_AGE_SECONDS, WorkerSupervisor
from tests.factories.slack_file import SlackFileMetadataFactory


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

    with pytest.raises(MissingSlackUserTokenError):
        asyncio.run(preparer.prepare(ViewerScope(team_id="T123", user_id="U123", file_id="F123")))

    user.auth_test.assert_not_awaited()
    assert list(tmp_path.iterdir()) == []


def test_wrong_user_token_stops_before_download(tmp_path: Path) -> None:
    user = _user_client()
    user.auth_test.return_value = {"team_id": "T123", "user_id": "U999"}
    download = AsyncMock()
    preparer = _preparer(tmp_path, user, download=download)

    with pytest.raises(SlackFileAccessDeniedError):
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


@pytest.mark.parametrize("failure_type", [SlackFileDownloadError, asyncio.CancelledError])
@pytest.mark.parametrize("cleanup_failure", ["locked-file", "missing-directory"])
def test_preparation_cleanup_preserves_original_failure(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, failure_type: type[BaseException], cleanup_failure: str
) -> None:
    failure = failure_type("original transfer failure")
    unlink = Path.unlink

    def locked(path: Path, missing_ok: bool = False) -> None:
        if path.name == "source":
            raise PermissionError("source locked")
        unlink(path, missing_ok=missing_ok)

    async def download(url: str, destination: Path, *, token: str, size_bytes: int, reader: FileReader) -> Path:
        if cleanup_failure == "locked-file":
            destination.write_bytes(b"partial")
            monkeypatch.setattr(Path, "unlink", locked)
        else:
            destination.parent.rmdir()
        raise failure

    with pytest.raises(failure_type) as raised:
        asyncio.run(
            _preparer(tmp_path, _user_client(), download=download).prepare(
                ViewerScope(team_id="T123", user_id="U123", file_id="F123")
            )
        )
    assert raised.value is failure


def test_cancelled_preparation_waits_for_the_writer_before_removing_its_source(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    entered, release = Event(), Event()
    finished = Event()
    written: list[Path] = []
    present_before_exit: list[bool] = []

    def write(url: str, destination: Path, *, token: str, size_bytes: int, reader: FileReader) -> Path:
        destination.write_bytes(b"partial")
        written.append(destination)
        entered.set()
        assert release.wait(2)
        present_before_exit.append(destination.exists())
        finished.set()
        raise SlackFileDownloadError("late transfer failure")

    monkeypatch.setattr(file_download, "download_slack_file", write)

    async def exercise() -> None:
        preparer = _preparer(tmp_path, _user_client(), download=file_download.download_slack_file_async)
        task = asyncio.create_task(preparer.prepare(ViewerScope(team_id="T123", user_id="U123", file_id="F123")))
        try:
            assert await asyncio.to_thread(entered.wait, 2)
            task.cancel()
            await asyncio.sleep(0)
            assert not task.done()
            assert written[0].exists()
            release.set()
            with pytest.raises(asyncio.CancelledError):
                await task
            assert finished.is_set()
            assert present_before_exit == [True]
            assert not written[0].parent.exists()
        finally:
            release.set()
            await asyncio.gather(task, return_exceptions=True)

    asyncio.run(exercise())


def test_orphan_reaper_can_remove_a_failed_preparation_after_unlock(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    written: list[Path] = []
    unlink = Path.unlink

    def locked(path: Path, missing_ok: bool = False) -> None:
        if path.name == "source":
            raise PermissionError("source locked")
        unlink(path, missing_ok=missing_ok)

    async def download(url: str, destination: Path, *, token: str, size_bytes: int, reader: FileReader) -> Path:
        destination.write_bytes(b"partial")
        written.append(destination)
        raise SlackFileDownloadError("transfer failed")

    async def exercise() -> None:
        with monkeypatch.context() as patch:
            patch.setattr(Path, "unlink", locked)
            with pytest.raises(SlackFileDownloadError):
                await _preparer(tmp_path, _user_client(), download=download).prepare(
                    ViewerScope(team_id="T123", user_id="U123", file_id="F123")
                )
        source = written[0]
        assert source.exists()
        now = max(source.stat().st_mtime, source.parent.stat().st_mtime) + DEFAULT_ORPHAN_FILE_AGE_SECONDS + 1
        supervisor = WorkerSupervisor(tmp_path, wall_clock=lambda: now)
        await supervisor.reap_idle()
        assert not source.parent.exists()

    asyncio.run(exercise())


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
    client.files_info.return_value = {"file": SlackFileMetadataFactory.build(id="F123", size=15)}
    return client
