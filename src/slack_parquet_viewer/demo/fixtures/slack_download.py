"""Download the recorded synthetic Parquet upload for the local demo."""

import os
from pathlib import Path
from typing import Literal

from dotenv import dotenv_values
from pydantic import BaseModel, ConfigDict, Field, ValidationError
from slack_sdk import WebClient
from slack_sdk.errors import SlackApiError

from slack_parquet_viewer.demo.fixtures.paths import DOWNLOADED_FIXTURE_PATH as DOWNLOADED_FIXTURE_PATH
from slack_parquet_viewer.demo.fixtures.paths import UPLOAD_RECORD_PATH as UPLOAD_RECORD_PATH
from slack_parquet_viewer.domain.file_info import MAX_PREVIEW_FILE_BYTES
from slack_parquet_viewer.domain.source_reader import ParquetReader
from slack_parquet_viewer.slack.file_download import download_slack_file


def download_example_slack_file(record_path: Path, destination: Path, *, token: str) -> Path:
    """Download the recorded synthetic Slack file for the local demo.

    Args:
        record_path: Upload record containing the file ID from the posting task.
        destination: Local Parquet path that the demo worker mounts read-only.
        token: Development bot token, used on the host and not passed to the Docker worker.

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
    try:
        return download_slack_file(
            file.url_private_download,
            destination,
            token=token,
            size_bytes=file.size,
            reader=ParquetReader(),
        )
    except ValueError as error:
        raise RuntimeError("Slack returned an unexpected private file URL") from error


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
    size: int = Field(gt=0, le=MAX_PREVIEW_FILE_BYTES)
    file_access: Literal["visible"]
    is_external: Literal[False]
    url_private_download: str = Field(min_length=1)


if __name__ == "__main__":
    main()
