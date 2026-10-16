"""Post a Work Object card for the recorded synthetic Slack file."""

import argparse
import json
import os
from pathlib import Path
from typing import Any, Literal

from dotenv import dotenv_values
from pydantic import BaseModel, ConfigDict, Field, ValidationError
from slack_sdk import WebClient
from slack_sdk.errors import SlackApiError

from slack_parquet_viewer.slack.work_object_details import file_card_metadata

ROOT = Path(__file__).resolve().parent.parent
UPLOAD_RECORD = ROOT / ".tools" / "example-parquet-upload.json"
CARD_RECORD = ROOT / ".tools" / "example-file-card.json"


def main() -> None:
    """Post a card and retain known message timestamps for debugging."""
    parser = argparse.ArgumentParser(description="Post a Work Object card for the synthetic Parquet fixture")
    parser.add_argument("--dry-run", action="store_true", help="Inspect public card metadata without posting")
    parser.add_argument("--repost", action="store_true", help="Compatibility flag; posting is repeatable by default")
    args = parser.parse_args()
    record = _upload_record()
    origin = _value("SPV_PUBLIC_ORIGIN")
    metadata = file_card_metadata(origin, record.file_id, "example-orders.parquet")
    if args.dry_run:
        print(json.dumps(metadata, indent=2))
        return
    previous_posts = _previous_posts(record)
    client = WebClient(token=_value("SLACK_BOT_TOKEN"))
    try:
        info = client.files_info(file=record.file_id).get("file")
        if not isinstance(info, dict) or info.get("id") != record.file_id:
            raise ValueError("Slack did not return the recorded file")
        thread_ts = _file_share_ts(info, record.channel_id)
        arguments: dict[str, Any] = {
            "channel": record.channel_id,
            "text": "Open example-orders.parquet in Slack Parquet Viewer",
            "metadata": metadata,
        }
        if thread_ts is not None:
            arguments["thread_ts"] = thread_ts
        pending_record = {
            "state": "pending",
            "file_id": record.file_id,
            "channel_id": record.channel_id,
            "previous_message_timestamps": previous_posts,
        }
        CARD_RECORD.write_text(json.dumps(pending_record) + "\n", encoding="utf-8")
        posted = client.chat_postMessage(**arguments)
    except SlackApiError as error:
        code = error.response.get("error", "unknown_error")
        raise RuntimeError(f"Slack could not post the file card: {code}") from None
    message_ts = posted.get("ts")
    if not isinstance(message_ts, str) or not message_ts:
        raise RuntimeError("Slack posted no message timestamp; inspect the channel before retrying")
    posted_record: dict[str, Any] = {
        "state": "posted",
        "file_id": record.file_id,
        "channel_id": record.channel_id,
        "message_ts": message_ts,
    }
    if previous_posts:
        posted_record["previous_message_timestamps"] = previous_posts
    CARD_RECORD.write_text(json.dumps(posted_record) + "\n", encoding="utf-8")
    print(f"Posted a Work Object card for {record.file_id} in {record.channel_id}")


def _upload_record() -> "_UploadRecord":
    """Read the previously posted synthetic file ID and channel."""
    if not UPLOAD_RECORD.is_file():
        raise ValueError("No recorded synthetic Slack upload is available")
    try:
        return _UploadRecord.model_validate_json(UPLOAD_RECORD.read_bytes())
    except ValidationError as error:
        raise ValueError("The synthetic upload record is invalid") from error


def _previous_posts(record: "_UploadRecord") -> list[str]:
    """Retain confirmed timestamps without blocking another test post."""
    if not CARD_RECORD.exists():
        return []
    try:
        previous = _CardRecord.model_validate_json(CARD_RECORD.read_bytes())
    except (OSError, ValidationError):
        return []
    if previous.file_id != record.file_id or previous.channel_id != record.channel_id:
        return []
    timestamps = previous.previous_message_timestamps[:]
    if previous.state == "posted" and previous.message_ts:
        timestamps.append(previous.message_ts)
    return timestamps


def _value(name: str) -> str:
    """Read one configured value without printing credentials."""
    value = os.environ.get(name) or dotenv_values(ROOT / ".env").get(name)
    if not isinstance(value, str) or not value:
        raise ValueError(f"{name} is required")
    return value


def _file_share_ts(file: dict[str, Any], channel_id: str) -> str | None:
    """Use the file's channel thread when Slack includes its share metadata."""
    shares = file.get("shares")
    if not isinstance(shares, dict):
        return None
    for visibility in ("public", "private"):
        channels = shares.get(visibility)
        if not isinstance(channels, dict):
            continue
        messages = channels.get(channel_id)
        if not isinstance(messages, list):
            continue
        for message in messages:
            if isinstance(message, dict):
                timestamp = message.get("ts")
                if isinstance(timestamp, str):
                    return timestamp
    return None


class _UploadRecord(BaseModel):
    model_config = ConfigDict(extra="ignore")

    file_id: str = Field(pattern=r"^F[A-Z0-9]+$")
    channel_id: str = Field(pattern=r"^[CG][A-Z0-9]+$")


class _CardRecord(BaseModel):
    model_config = ConfigDict(extra="ignore")

    state: Literal["pending", "posted"]
    file_id: str = Field(pattern=r"^F[A-Z0-9]+$")
    channel_id: str = Field(pattern=r"^[CG][A-Z0-9]+$")
    message_ts: str | None = None
    previous_message_timestamps: list[str] = Field(default_factory=list)


if __name__ == "__main__":
    main()
