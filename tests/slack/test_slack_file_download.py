"""Check cancellation does not outlive a private-file writer."""

import asyncio
from http.client import HTTPException
from pathlib import Path
from threading import Event
from unittest.mock import Mock

import pytest

from rowside.domain.source_reader import CsvReader, FileReader, JsonReader, ParquetReader
from rowside.slack import file_download


@pytest.mark.parametrize(
    ("filename", "body", "reader"),
    [
        ("orders.csv", b"id,status\n1,A\n", CsvReader()),
        ("orders.json", b'[{"id":1}]', JsonReader()),
        ("orders.jsonl", b'{"id":1}\n', JsonReader(layout="newline_delimited")),
    ],
)
def test_text_download_keeps_the_original_bytes(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, filename: str, body: bytes, reader: FileReader
) -> None:
    response = Mock(status=200)
    response.read1.side_effect = [body, b""]
    connection = Mock(sock=None)
    connection.getresponse.return_value = response
    monkeypatch.setattr(file_download, "HTTPSConnection", lambda host, timeout: connection)
    destination = tmp_path / "source"

    result = file_download.download_slack_file(
        f"https://files.slack.com/files-pri/T123-F123/download/{filename}",
        destination,
        token="xoxp-test",
        size_bytes=len(body),
        reader=reader,
    )

    assert result.read_bytes() == body
    connection.close.assert_called_once()


@pytest.mark.parametrize("stage", ["request", "getresponse", "read1"])
@pytest.mark.parametrize("failure_type", [TimeoutError, HTTPException], ids=["timeout", "http"])
def test_transport_failure_is_a_download_error(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, stage: str, failure_type: type[Exception]
) -> None:
    failure = failure_type("transfer failed")
    response = Mock(status=200)
    response.read1.side_effect = [b"id\n", failure]
    connection = Mock(sock=None)
    connection.getresponse.return_value = response
    if stage != "read1":
        getattr(connection, stage).side_effect = failure
    monkeypatch.setattr(file_download, "HTTPSConnection", lambda host, timeout: connection)
    destination = tmp_path / "private" / "source"

    with pytest.raises(file_download.SlackFileDownloadError) as raised:
        file_download.download_slack_file(
            "https://files.slack.com/files-pri/T123-F123/download/orders.csv",
            destination,
            token="xoxp-test",
            size_bytes=5,
            reader=CsvReader(),
        )

    assert raised.value.__cause__ is failure
    assert not destination.exists()
    assert list(destination.parent.iterdir()) == []
    connection.close.assert_called_once()


@pytest.mark.parametrize("writer_fails", [False, True], ids=["success", "late-failure"])
def test_cancelled_download_waits_for_writer_exit(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, writer_fails: bool
) -> None:
    entered = Event()
    resume = Event()
    finished = Event()
    destination = tmp_path / "source.parquet"

    def blocked_download(url: str, path: Path, *, token: str, size_bytes: int, reader: FileReader) -> Path:
        entered.set()
        assert resume.wait(2)
        if writer_fails:
            finished.set()
            raise file_download.SlackFileDownloadError("late writer failure")
        path.write_bytes(b"PAR1testPAR1")
        finished.set()
        return path

    monkeypatch.setattr(file_download, "download_slack_file", blocked_download)

    async def exercise() -> None:
        task = asyncio.create_task(
            file_download.download_slack_file_async(
                "https://files.slack.com/test",
                destination,
                token="x",
                size_bytes=12,
                reader=ParquetReader(),
            )
        )
        try:
            assert await asyncio.to_thread(entered.wait, 2)
            task.cancel()
            await asyncio.sleep(0)
            task.cancel()
            await asyncio.sleep(0)
            assert not task.done()
            resume.set()
            with pytest.raises(asyncio.CancelledError):
                await task
            assert finished.is_set()
        finally:
            resume.set()
            await asyncio.gather(task, return_exceptions=True)

    asyncio.run(exercise())
    if writer_fails:
        assert not destination.exists()
    else:
        assert destination.read_bytes() == b"PAR1testPAR1"


def test_eof_after_deadline_does_not_replace_existing_destination(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    clock = [0.0]
    chunks = iter((b"new", b""))

    def read(_size: int) -> bytes:
        chunk = next(chunks)
        if not chunk:
            clock[0] = file_download.DOWNLOAD_DEADLINE_SECONDS + 1
        return chunk

    response = Mock(status=200)
    response.read1.side_effect = read
    connection = Mock(sock=None)
    connection.getresponse.return_value = response
    monkeypatch.setattr(file_download, "HTTPSConnection", lambda host, timeout: connection)
    monkeypatch.setattr(file_download, "monotonic", lambda: clock[0])
    destination = tmp_path / "source"
    destination.write_bytes(b"previous")

    with pytest.raises(file_download.SlackFileDownloadError, match="two minutes"):
        file_download.download_slack_file(
            "https://files.slack.com/test", destination, token="x", size_bytes=3, reader=CsvReader()
        )

    assert destination.read_bytes() == b"previous"
    assert list(tmp_path.glob(".slack-file-*")) == []


def test_failed_connection_close_does_not_skip_temporary_cleanup(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    response = Mock(status=200)
    response.read1.side_effect = [b"short", b""]
    connection = Mock(sock=None)
    connection.getresponse.return_value = response
    connection.close.side_effect = OSError("close failed")
    monkeypatch.setattr(file_download, "HTTPSConnection", lambda host, timeout: connection)

    with pytest.raises(file_download.SlackFileDownloadError, match="reported size"):
        file_download.download_slack_file(
            "https://files.slack.com/test", tmp_path / "source", token="x", size_bytes=10, reader=CsvReader()
        )

    assert list(tmp_path.iterdir()) == []
    connection.close.assert_called_once()


def test_failed_temporary_removal_preserves_transfer_error(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    response = Mock(status=200)
    response.read1.side_effect = [b"short", b""]
    connection = Mock(sock=None)
    connection.getresponse.return_value = response
    monkeypatch.setattr(file_download, "HTTPSConnection", lambda host, timeout: connection)
    unlink = Path.unlink

    def locked(path: Path, missing_ok: bool = False) -> None:
        if path.name.startswith(".slack-file-"):
            raise PermissionError("temporary file locked")
        unlink(path, missing_ok=missing_ok)

    monkeypatch.setattr(Path, "unlink", locked)
    with pytest.raises(file_download.SlackFileDownloadError, match="reported size"):
        file_download.download_slack_file(
            "https://files.slack.com/test", tmp_path / "source", token="x", size_bytes=10, reader=CsvReader()
        )
    connection.close.assert_called_once()
    assert not (tmp_path / "source").exists()


def test_valid_download_survives_connection_cleanup_failure(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    response = Mock(status=200)
    response.read1.side_effect = [b"id\n", b""]
    connection = Mock(sock=None)
    connection.getresponse.return_value = response
    connection.close.side_effect = OSError("close failed")
    monkeypatch.setattr(file_download, "HTTPSConnection", lambda host, timeout: connection)
    destination = tmp_path / "source"

    assert (
        file_download.download_slack_file(
            "https://files.slack.com/test", destination, token="x", size_bytes=3, reader=CsvReader()
        )
        == destination
    )
    assert destination.read_bytes() == b"id\n"
    assert list(tmp_path.glob(".slack-file-*")) == []
    assert "Could not close Slack download connection" in caplog.text


@pytest.mark.parametrize(
    ("body", "reported_size", "reader"),
    [
        (b"longer", 3, CsvReader()),
        (b"short", 8, CsvReader()),
        (b"FAILbodyPAR1", 12, ParquetReader()),
        (b"PAR1bodyFAIL", 12, ParquetReader()),
    ],
    ids=["oversized", "truncated", "parquet-header", "parquet-footer"],
)
def test_invalid_file_never_replaces_an_existing_destination(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, body: bytes, reported_size: int, reader: FileReader
) -> None:
    response = Mock(status=200)
    response.read1.side_effect = [body, b""]
    connection = Mock(sock=None)
    connection.getresponse.return_value = response
    monkeypatch.setattr(file_download, "HTTPSConnection", lambda host, timeout: connection)
    destination = tmp_path / "source"
    destination.write_bytes(b"previous")
    with pytest.raises(file_download.SlackFileDownloadError):
        file_download.download_slack_file(
            "https://files.slack.com/test", destination, token="x", size_bytes=reported_size, reader=reader
        )
    assert destination.read_bytes() == b"previous"
    assert list(tmp_path.glob(".slack-file-*")) == []


def test_uncancelled_async_download_preserves_writer_failure(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    failure = file_download.SlackFileDownloadError("transfer failed")
    monkeypatch.setattr(file_download, "download_slack_file", Mock(side_effect=failure))
    with pytest.raises(file_download.SlackFileDownloadError) as raised:
        asyncio.run(
            file_download.download_slack_file_async(
                "https://files.slack.com/test", tmp_path / "source", token="x", size_bytes=3, reader=CsvReader()
            )
        )
    assert raised.value is failure
