"""Check cancellation does not outlive a private-file writer."""

import asyncio
from pathlib import Path
from threading import Event
from unittest.mock import Mock

import pytest

from slack_parquet_viewer.domain.source_reader import CsvReader, FileReader, JsonReader, ParquetReader
from slack_parquet_viewer.slack import file_download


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


def test_cancelled_download_waits_for_writer_exit(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    entered = Event()
    resume = Event()
    destination = tmp_path / "source.parquet"

    def blocked_download(url: str, path: Path, *, token: str, size_bytes: int, reader: FileReader) -> Path:
        entered.set()
        assert resume.wait(2)
        path.write_bytes(b"PAR1testPAR1")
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
        assert await asyncio.to_thread(entered.wait, 2)
        task.cancel()
        await asyncio.sleep(0)
        assert not task.done()
        resume.set()
        with pytest.raises(asyncio.CancelledError):
            await task

    asyncio.run(exercise())
    assert destination.read_bytes() == b"PAR1testPAR1"
