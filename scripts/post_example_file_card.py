"""Slack CLI for uploading a synthetic fixture and replying with its Work Object file card.

Generates Parquet, CSV, JSON, or XLSX demo data, uploads it via
`files_upload_v2`, polls for the channel share timestamp, and posts a thread
reply carrying `file_card_metadata`.
"""

import argparse
import re
from pathlib import Path
from time import sleep
from typing import Any

from slack_sdk import WebClient
from slack_sdk.errors import SlackApiError

from rowside.demo.fixtures.orders import write_example_csv, write_example_json, write_example_parquet
from rowside.demo.fixtures.paths import (
    DEFAULT_CSV_FIXTURE_PATH,
    DEFAULT_FIXTURE_PATH,
    DEFAULT_JSON_FIXTURE_PATH,
    DEFAULT_XLSX_FIXTURE_PATH,
)
from rowside.demo.fixtures.workbook import write_example_workbook
from rowside.demo.posting_records import previous_message_timestamps, read_record, write_record
from rowside.domain.file_format import FileFormat
from rowside.runtime_environment import load_environment, runtime_path
from rowside.settings import DEFAULT_POST_RECORD_DIRECTORY
from rowside.slack.embed_policy import validate_viewer_origin
from rowside.slack.work_object_details import file_card_metadata

ROOT = Path(__file__).resolve().parent.parent
_COMMENT = "Synthetic example orders for testing the viewer. No real Slack data is included."
_SHARE_RETRY_DELAYS = (0.0, 0.25, 0.5, 1.0, 2.0, 4.0)


def main(argv: list[str] | None = None) -> None:
    """Generate, upload, and attach a Work Object card for a synthetic fixture.

    Parses `argv` (or `sys.argv[1:]`) for optional `channel_id` (defaulting to
    the last recorded card or upload record), `--format` (`parquet`, `csv`,
    `json`, `xlsx`), `--dry-run`, and `--env-file`. `--dry-run` writes the
    local fixture and prints its size and destination channel without
    contacting Slack or requiring `ROWSIDE_PUBLIC_ORIGIN` / `SLACK_BOT_TOKEN`.

    Live runs require a valid `ROWSIDE_PUBLIC_ORIGIN` and `xoxb-` bot token.
    They persist intermediate states (`uploading`, `uploaded`, `card_pending`,
    `posted`) in `example-file-card.json` and file history in
    `example-<format>-upload.json`. After uploading, the CLI polls `files.info`
    briefly for the share message timestamp and replies in that thread with
    `file_card_metadata`.

    Raises:
        ValueError: If `--env-file`, the channel ID, origin, or bot token is
            missing or invalid.
        RuntimeError: If upload, share-post lookup, or card posting fails.
    """
    parser = argparse.ArgumentParser(
        prog="pixi run post-example-card file", description="Post a synthetic file and its Work Object card"
    )
    parser.add_argument("channel_id", nargs="?", help="Slack channel ID; defaults to the last recorded channel")
    parser.add_argument("--format", type=FileFormat, choices=list(FileFormat), default=FileFormat.PARQUET)
    parser.add_argument("--dry-run", action="store_true", help="Generate the fixture without contacting Slack")
    parser.add_argument("--repost", action="store_true", help=argparse.SUPPRESS)
    parser.add_argument("--env-file", type=Path, help="Use only this profile's Slack and Rowside values")
    args = parser.parse_args(argv)
    environment = load_environment(ROOT, args.env_file)
    card_record = (
        runtime_path(ROOT, environment, "ROWSIDE_POST_RECORD_DIRECTORY", DEFAULT_POST_RECORD_DIRECTORY)
        / "example-file-card.json"
    )
    channel_id = _channel_id(args.channel_id, card_record)
    file_format: FileFormat = args.format
    path = _fixture(file_format)
    if args.dry_run:
        print(f"Ready to post {path.name} ({path.stat().st_size} bytes) in {channel_id}, then reply with its card")
        return

    origin = validate_viewer_origin(_value("ROWSIDE_PUBLIC_ORIGIN", environment))
    bot_token = _value("SLACK_BOT_TOKEN", environment)
    if not bot_token.startswith("xoxb-"):
        raise ValueError("SLACK_BOT_TOKEN must be a bot token")
    client = WebClient(token=bot_token)
    previous_posts = previous_message_timestamps(card_record, channel_id)
    write_record(
        card_record,
        {
            "state": "uploading",
            "channel_id": channel_id,
            "file_format": file_format.value,
            "previous_message_timestamps": previous_posts,
        },
    )
    file_id, file_info = _upload_fixture(client, channel_id, path)
    upload_record = _upload_record_path(card_record, file_format)
    prior_file_ids = _previous_file_ids(upload_record, channel_id)
    write_record(upload_record, {"file_id": file_id, "channel_id": channel_id, "previous_file_ids": prior_file_ids})
    pending = {
        "state": "uploaded",
        "file_id": file_id,
        "channel_id": channel_id,
        "file_format": file_format.value,
        "previous_message_timestamps": previous_posts,
    }
    write_record(card_record, pending)
    thread_ts, message_ts = _post_card(
        client, channel_id, file_id, file_info, path.name, origin, pending, card_record=card_record
    )
    write_record(card_record, {**pending, "state": "posted", "thread_ts": thread_ts, "message_ts": message_ts})
    print(f"Posted {path.name} and its card in {channel_id}; file ID: {file_id}")


def _channel_id(argument: str | None, card_record: Path) -> str:
    """Use an explicit channel or the last recorded test channel."""
    candidate = argument
    if candidate is None:
        for path in (card_record, *(_upload_record_path(card_record, item) for item in FileFormat)):
            record = read_record(path)
            value = record.get("channel_id")
            if isinstance(value, str):
                candidate = value
                break
    if candidate is None or re.fullmatch(r"[CG][A-Z0-9]+", candidate) is None:
        raise ValueError("Pass a Slack channel ID beginning with C or G")
    return candidate


def _upload_fixture(client: WebClient, channel_id: str, path: Path) -> tuple[str, dict[str, Any]]:
    """Upload one new channel file post and return its Slack metadata."""
    try:
        uploaded = client.files_upload_v2(
            channel=channel_id,
            file=str(path),
            filename=path.name,
            title=path.name,
            initial_comment=_COMMENT,
        )
    except SlackApiError as error:
        code = error.response.get("error", "unknown_error")
        raise RuntimeError(f"Slack could not upload the example file: {code}") from None
    file_info = uploaded.get("file")
    if not isinstance(file_info, dict):
        raise RuntimeError("Slack upload returned no file ID; inspect the channel before retrying")
    file_id = file_info.get("id")
    if not isinstance(file_id, str) or re.fullmatch(r"F[A-Z0-9]+", file_id) is None:
        raise RuntimeError("Slack upload returned no file ID; inspect the channel before retrying")
    return file_id, file_info


def _post_card(
    client: WebClient,
    channel_id: str,
    file_id: str,
    file_info: dict[str, Any],
    filename: str,
    origin: str,
    pending: dict[str, Any],
    *,
    card_record: Path,
) -> tuple[str, str]:
    """Find the file post and reply only in its thread."""
    thread_ts = _uploaded_thread_ts(client, file_id, channel_id, file_info)
    if thread_ts is None:
        raise RuntimeError("File uploaded, but Slack returned no post timestamp; inspect the channel")
    metadata = file_card_metadata(origin, file_id, filename)
    write_record(card_record, {**pending, "state": "card_pending", "thread_ts": thread_ts})
    try:
        posted = client.chat_postMessage(
            channel=channel_id,
            thread_ts=thread_ts,
            text=f"Open {filename} in the viewer",
            metadata=metadata,
        )
    except SlackApiError as error:
        code = error.response.get("error", "unknown_error")
        raise RuntimeError(f"File uploaded, but Slack could not post its card: {code}") from None
    message_ts = posted.get("ts")
    if not isinstance(message_ts, str) or not message_ts:
        raise RuntimeError("Slack returned no card timestamp; inspect the file thread")
    return thread_ts, message_ts


def _uploaded_thread_ts(client: WebClient, file_id: str, channel_id: str, uploaded_file: dict[str, Any]) -> str | None:
    """Wait briefly for Slack to attach share metadata to a new upload."""
    timestamp = _file_share_ts(uploaded_file, channel_id)
    if timestamp is not None:
        return timestamp
    for delay in _SHARE_RETRY_DELAYS:
        if delay:
            sleep(delay)
        try:
            details = client.files_info(file=file_id).get("file")
        except SlackApiError as error:
            code = error.response.get("error", "unknown_error")
            raise RuntimeError(f"File uploaded, but Slack could not locate its post: {code}") from None
        if isinstance(details, dict):
            timestamp = _file_share_ts(details, channel_id)
            if timestamp is not None:
                return timestamp
    return None


def _fixture(file_format: FileFormat) -> Path:
    """Generate the requested fixture under the ignored data directory."""
    if file_format is FileFormat.PARQUET:
        return write_example_parquet(ROOT / DEFAULT_FIXTURE_PATH)
    if file_format is FileFormat.CSV:
        return write_example_csv(ROOT / DEFAULT_CSV_FIXTURE_PATH)
    if file_format is FileFormat.JSON:
        return write_example_json(ROOT / DEFAULT_JSON_FIXTURE_PATH)
    if file_format is FileFormat.XLSX:
        return write_example_workbook(ROOT / DEFAULT_XLSX_FIXTURE_PATH)
    raise ValueError("Unsupported fixture format")


def _upload_record_path(card_record: Path, file_format: FileFormat) -> Path:
    """Keep the latest upload for each fixture format."""
    return card_record.parent / f"example-{file_format.value}-upload.json"


def _previous_file_ids(path: Path, channel_id: str) -> list[str]:
    """Retain confirmed uploads when posting another fixture."""
    record = read_record(path)
    if record.get("channel_id") != channel_id:
        return []
    history = record.get("previous_file_ids")
    previous = [value for value in history if isinstance(value, str)] if isinstance(history, list) else []
    file_id = record.get("file_id")
    if isinstance(file_id, str):
        previous.append(file_id)
    return previous


def _value(name: str, environment: dict[str, str]) -> str:
    """Read one configured value without printing credentials."""
    value = environment.get(name)
    if not isinstance(value, str) or not value:
        raise ValueError(f"{name} is required")
    return value


def _file_share_ts(file: dict[str, Any], channel_id: str) -> str | None:
    """Find the top-level message Slack created for the uploaded file."""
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


if __name__ == "__main__":
    main()
