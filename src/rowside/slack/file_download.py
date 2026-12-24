"""Host-side bounded Slack private file downloader (`download_slack_file`, `download_slack_file_async`).

Streams authorized files directly from `files.slack.com` using a host-only
token so worker processes never see Slack credentials.
"""

import asyncio
import logging
import os
import tempfile
from http.client import HTTPException, HTTPSConnection
from pathlib import Path
from time import monotonic

from rowside.domain.file_format import FileFormat
from rowside.domain.file_info import MAX_PREVIEW_FILE_BYTES
from rowside.domain.source_reader import FileReader
from rowside.slack.file_url import private_slack_file_target

DOWNLOAD_CHUNK_BYTES = 1024 * 1024  # Read at most 1 MiB from Slack at a time.
DOWNLOAD_DEADLINE_SECONDS = 120
_LOGGER = logging.getLogger(__name__)


class SlackFileDownloadError(RuntimeError):
    """Raised when a private Slack file download fails, times out, or fails size/format checks."""


def download_slack_file(url: str, destination: Path, *, token: str, size_bytes: int, reader: FileReader) -> Path:
    """Download a validated private Slack file into `destination` via an atomic temp file.

    Connects directly to `files.slack.com` over HTTPS with host-only `token`
    and without following redirects, enforcing a `DOWNLOAD_DEADLINE_SECONDS`
    (120 s) total deadline, per-read socket timeouts capped at 30 s, exact byte
    count matching `size_bytes`, and the `MAX_PREVIEW_FILE_BYTES` ceiling.
    Creates `destination.parent` with mode `0o700` (propagating `OSError` if
    directory creation fails). For `FileFormat.PARQUET`, verifies the 4-byte
    `PAR1` header and footer before calling `os.replace` and returning
    `destination`. Always closes the HTTPS connection and unlinks any leftover
    temp file in `finally`.

    Raises:
        ValueError: If `token` is empty, `size_bytes` is outside
            `(0, MAX_PREVIEW_FILE_BYTES]`, or `url` is not a valid private
            `files.slack.com` URL.
        SlackFileDownloadError: If HTTP status is not 200, transfer/OS errors
            occur, the deadline expires, byte count mismatches, or a Parquet
            file lacks `PAR1` header/footer magic.
    """
    if not token:
        raise ValueError("Slack user token is required")
    if not 0 < size_bytes <= MAX_PREVIEW_FILE_BYTES:
        raise ValueError("Slack file size exceeds the preview limit")
    target = private_slack_file_target(url)
    deadline = monotonic() + DOWNLOAD_DEADLINE_SECONDS
    destination.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    temporary_path: Path | None = None
    connection = HTTPSConnection("files.slack.com", timeout=30)
    try:
        connection.request("GET", target, headers={"Authorization": f"Bearer {token}"})
        response = connection.getresponse()
        if response.status != 200:
            raise SlackFileDownloadError("Slack file download did not return HTTP 200")
        with tempfile.NamedTemporaryFile(
            mode="w+b", dir=destination.parent, prefix=".slack-file-", delete=False
        ) as temp:
            temporary_path = Path(temp.name)
            count = 0
            while True:
                remaining = deadline - monotonic()
                if remaining <= 0:
                    raise SlackFileDownloadError("Slack file download exceeded two minutes")
                if connection.sock is not None:
                    connection.sock.settimeout(min(30.0, remaining))
                chunk = response.read1(DOWNLOAD_CHUNK_BYTES)
                if not chunk:
                    break
                count += len(chunk)
                if count > size_bytes or count > MAX_PREVIEW_FILE_BYTES:
                    raise SlackFileDownloadError("Slack file exceeds its reported size or the preview limit")
                temp.write(chunk)
            if count != size_bytes:
                raise SlackFileDownloadError("Slack file download ended before its reported size")
            if reader.format is FileFormat.PARQUET:
                temp.seek(0)
                if count < 8 or temp.read(4) != b"PAR1":
                    raise SlackFileDownloadError("Slack file is not a Parquet file")
                temp.seek(-4, os.SEEK_END)
                if temp.read(4) != b"PAR1":
                    raise SlackFileDownloadError("Slack file is not a complete Parquet file")
        if monotonic() >= deadline:
            raise SlackFileDownloadError("Slack file download exceeded two minutes")
        os.replace(temporary_path, destination)
        return destination
    except (HTTPException, OSError) as error:
        raise SlackFileDownloadError("Could not download the Slack file") from error
    finally:
        try:
            connection.close()
        except Exception:
            _LOGGER.warning("Could not close Slack download connection", exc_info=True)
        if temporary_path is not None:
            try:
                temporary_path.unlink(missing_ok=True)
            except OSError:
                _LOGGER.warning("Could not remove temporary Slack download", exc_info=True)


async def download_slack_file_async(
    url: str, destination: Path, *, token: str, size_bytes: int, reader: FileReader
) -> Path:
    """Run `download_slack_file` in a worker thread, letting cleanup finish if cancelled.

    Shields the background download task so temp-file and socket cleanup always
    complete. Because the worker thread is not interrupted, a cancelled call
    still waits for it to exit (up to `DOWNLOAD_DEADLINE_SECONDS`) and may
    finish writing `destination`, so callers must clean up `destination` on
    `asyncio.CancelledError`. Consumes any late thread exception before
    re-raising `asyncio.CancelledError`.
    """
    task = asyncio.create_task(
        asyncio.to_thread(download_slack_file, url, destination, token=token, size_bytes=size_bytes, reader=reader)
    )
    interrupted: asyncio.CancelledError | None = None
    while not task.done():
        try:
            await asyncio.shield(task)
        except asyncio.CancelledError as error:
            if task.cancelled():
                raise
            if interrupted is None:
                interrupted = error
        except Exception:
            if interrupted is None:
                raise
    if interrupted is not None:
        if not task.cancelled():
            task.exception()
        raise interrupted
    return task.result()
