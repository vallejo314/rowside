"""Check cancellation does not outlive a private-file writer."""

import asyncio
from pathlib import Path
from threading import Event

import pytest

from slack_parquet_viewer.slack import file_download


def test_cancelled_download_waits_for_writer_exit(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    entered = Event()
    resume = Event()
    destination = tmp_path / "source.parquet"

    def blocked_download(url: str, path: Path, *, token: str, size_bytes: int) -> Path:
        entered.set()
        assert resume.wait(2)
        path.write_bytes(b"PAR1testPAR1")
        return path

    monkeypatch.setattr(file_download, "download_slack_parquet", blocked_download)

    async def exercise() -> None:
        task = asyncio.create_task(
            file_download.download_slack_parquet_async(
                "https://files.slack.com/test", destination, token="x", size_bytes=12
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
