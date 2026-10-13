"""Download the recorded synthetic Parquet upload for the local demo."""

import os
import tempfile
from http.client import HTTPSConnection
from pathlib import Path
from typing import Literal
from urllib.parse import urlsplit

from dotenv import dotenv_values
from pydantic import BaseModel, ConfigDict, Field, ValidationError
from slack_sdk import WebClient
from slack_sdk.errors import SlackApiError

UPLOAD_RECORD_PATH = Path(".tools/example-parquet-upload.json")
DOWNLOADED_FIXTURE_PATH = Path("data/slack-example-orders.parquet")
MAX_SLACK_FIXTURE_BYTES = 25 * 1024 * 1024  # Reject files larger than 25 MiB.
DOWNLOAD_CHUNK_BYTES = 1024 * 1024  # Limit each read to 1 MiB.


def download_example_slack_file(record_path: Path, destination: Path, *, token: str) -> Path:
    """Download the recorded synthetic Slack file for the local demo.

    Args:
        record_path: Upload record containing the file ID from the posting task.
        destination: Local Parquet path that the demo worker mounts read-only.
        token: Development bot token, used on the host and never passed to the worker.

    Returns:
        Path to the complete downloaded Parquet file.

    Raises:
        ValueError: If the token is missing or the upload record is invalid.
        RuntimeError: If Slack metadata, the download URL, or file bytes fail validation.
    """
    if not token.startswith("xoxb-"):
        raise ValueError("SLACK_BOT_TOKEN is required")
    if not record_path.is_file():
        raise ValueError("No example upload record; post the fixture to Slack first")
    try:
        record = _UploadRecord.model_validate_json(record_path.read_bytes())
    except ValidationError as error:
        raise ValueError("The example upload record has an invalid file ID") from error
    try:
        response = WebClient(token=token).files_info(file=record.file_id)
    except SlackApiError as error:
        code = error.response.get("error", "unknown_error")
        raise RuntimeError(f"Slack could not read the example file: {code}") from None
    try:
        file = _DownloadableFile.model_validate(response.get("file"))
    except ValidationError as error:
        raise RuntimeError("Slack did not return a visible, bounded example Parquet file") from error
    if file.id != record.file_id:
        raise RuntimeError("Slack returned a different file from the recorded upload")
    parts = urlsplit(file.url_private_download)
    if (
        parts.scheme != "https"
        or parts.hostname != "files.slack.com"
        or parts.port is not None
        or parts.username is not None
        or parts.password is not None
        or parts.fragment
    ):
        raise RuntimeError("Slack returned an unexpected private file URL")

    target = parts.path + (f"?{parts.query}" if parts.query else "")
    destination.parent.mkdir(parents=True, exist_ok=True)
    temporary_path: Path | None = None
    connection = HTTPSConnection("files.slack.com", timeout=30)
    try:
        connection.request("GET", target, headers={"Authorization": f"Bearer {token}"})
        file_response = connection.getresponse()
        if file_response.status != 200:
            raise RuntimeError(f"Slack file download returned HTTP {file_response.status}")
        with tempfile.NamedTemporaryFile(
            mode="w+b", dir=destination.parent, prefix=".slack-file-", delete=False
        ) as temp:
            temporary_path = Path(temp.name)
            count = 0
            while chunk := file_response.read(DOWNLOAD_CHUNK_BYTES):
                count += len(chunk)
                if count > MAX_SLACK_FIXTURE_BYTES or count > file.size:
                    raise RuntimeError("Slack file exceeds its reported size or the local download cap")
                temp.write(chunk)
            if count != file.size:
                raise RuntimeError("Slack file download ended before its reported size")
            temp.seek(0)
            if count < 8 or temp.read(4) != b"PAR1":
                raise RuntimeError("Slack file is not a Parquet file")
            temp.seek(-4, os.SEEK_END)
            if temp.read(4) != b"PAR1":
                raise RuntimeError("Slack file is not a complete Parquet file")
        os.replace(temporary_path, destination)
        return destination
    finally:
        connection.close()
        if temporary_path is not None:
            temporary_path.unlink(missing_ok=True)


def main() -> None:
    """Download the recorded synthetic fixture using the local bot token."""
    token = os.environ.get("SLACK_BOT_TOKEN") or dotenv_values(".env").get("SLACK_BOT_TOKEN")
    if not isinstance(token, str):
        raise ValueError("SLACK_BOT_TOKEN is required")
    path = download_example_slack_file(UPLOAD_RECORD_PATH, DOWNLOADED_FIXTURE_PATH, token=token)
    print(f"Downloaded the posted example Parquet to {path.resolve()}")
    print("Run: SPV_DEMO_USE_SLACK_FILE=1 pixi run -e dev web-demo")


class _UploadRecord(BaseModel):
    model_config = ConfigDict(extra="ignore")

    file_id: str = Field(pattern=r"^F[A-Z0-9]+$")


class _DownloadableFile(BaseModel):
    model_config = ConfigDict(extra="ignore")

    id: str = Field(pattern=r"^F[A-Z0-9]+$")
    name: Literal["example-orders.parquet"]
    size: int = Field(gt=0, le=MAX_SLACK_FIXTURE_BYTES)
    file_access: Literal["visible"]
    is_external: Literal[False]
    url_private_download: str = Field(min_length=1)


if __name__ == "__main__":
    main()
