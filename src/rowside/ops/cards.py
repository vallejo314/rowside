"""Slack demo card posting commands for synthetic files and database readers.

Uploads synthetic Parquet, CSV, JSON, or XLSX fixtures with Work Object file
cards, or posts synthetic database-reader Item cards. Tracks local posting
state on disk without storing Slack credentials.
"""

import argparse
import re
import sys
from collections.abc import Callable, Sequence
from pathlib import Path
from time import sleep
from typing import Any

from slack_sdk import WebClient
from slack_sdk.errors import SlackApiError

from rowside.demo.fixtures.paths import DEFAULT_FIXTURE_PATH
from rowside.demo.posting_records import previous_message_timestamps, read_record, write_record
from rowside.domain.file_format import FileFormat
from rowside.ops.demo_files import generate_demo_files
from rowside.runtime_environment import load_environment, runtime_path
from rowside.settings import DEFAULT_POST_RECORD_DIRECTORY
from rowside.slack.db_reader_card import database_reader_card_metadata
from rowside.slack.embed_policy import validate_viewer_origin
from rowside.slack.work_object_details import database_reader_entity_url, file_card_metadata

SHARE_RETRY_DELAYS = (0.0, 0.25, 0.5, 1.0, 2.0, 4.0)
_COMMENT = "Synthetic example orders for testing the viewer. No real Slack data is included."
_FILE_CARD_RECORD_NAME = "example-file-card.json"
_DB_CARD_RECORD_NAME = "example-db-card.json"

type SlackClientFactory = Callable[..., Any]


def run_post_card(
    argv: Sequence[str] | None = None,
    *,
    root: Path | None = None,
    client_factory: SlackClientFactory = WebClient,
    prog: str = "rowside post-card",
) -> int:
    """Dispatch `file` or `db` synthetic card posting subcommands."""
    arguments = list(sys.argv[1:] if argv is None else argv)
    parser = argparse.ArgumentParser(prog=prog, description="Post a synthetic Rowside Work Object card to Slack")
    parser.add_argument("kind", choices=("file", "db"), help="Card type")
    if not arguments or arguments[0] in ("-h", "--help"):
        parser.parse_args(arguments)
        return 0
    kind = parser.parse_args(arguments[:1]).kind
    if kind == "file":
        return run_post_file_card(arguments[1:], root=root, client_factory=client_factory, prog=f"{prog} file")
    return run_post_db_card(arguments[1:], root=root, client_factory=client_factory, prog=f"{prog} db")


def run_post_file_card(
    argv: Sequence[str] | None = None,
    *,
    root: Path | None = None,
    client_factory: SlackClientFactory = WebClient,
    share_retry_delays: Sequence[float] = SHARE_RETRY_DELAYS,
    prog: str = "rowside post-card file",
) -> int:
    """Generate, upload, and attach a Work Object card for a synthetic fixture.

    Resolves `.env`, fixtures, and posting records relative to `root` (or
    `Path.cwd()`). When no `channel_id` argument is passed, reuses the last
    recorded channel from the card or per-format upload records. Writes the
    requested fixture even under `--dry-run`, which returns `0` without
    checking `ROWSIDE_PUBLIC_ORIGIN`, checking `SLACK_BOT_TOKEN`, or calling
    Slack. Otherwise uploads via `client_factory(token=...)`, polls
    `files.info` using `share_retry_delays` only if the upload reply omits the
    channel share timestamp, posts the threaded card, and records local state
    transitions without storing credentials. Returns `0` on success.

    Raises:
        ValueError: If an explicit `--env-file` does not exist or has legacy
            settings, or if the channel ID, `ROWSIDE_PUBLIC_ORIGIN`, or
            `SLACK_BOT_TOKEN` is missing or invalid.
        RuntimeError: If upload, share-post lookup, or card posting fails.
    """
    base_root = root if root is not None else Path.cwd()
    parser = argparse.ArgumentParser(prog=prog, description="Post a synthetic file and its Work Object card")
    parser.add_argument("channel_id", nargs="?", help="Slack channel ID; defaults to the last recorded channel")
    parser.add_argument("--format", type=FileFormat, choices=list(FileFormat), default=FileFormat.PARQUET)
    parser.add_argument("--dry-run", action="store_true", help="Generate the fixture without contacting Slack")
    parser.add_argument("--repost", action="store_true", help=argparse.SUPPRESS)
    parser.add_argument("--env-file", type=Path, help="Use only this profile's Slack and Rowside values")
    args = parser.parse_args(argv)
    environment = load_environment(base_root, args.env_file)
    card_record = (
        runtime_path(base_root, environment, "ROWSIDE_POST_RECORD_DIRECTORY", DEFAULT_POST_RECORD_DIRECTORY)
        / _FILE_CARD_RECORD_NAME
    )
    channel_id = _file_channel_id(args.channel_id, card_record)
    file_format: FileFormat = args.format
    path = generate_demo_files(base_root / DEFAULT_FIXTURE_PATH.parent, formats=(file_format,))[0]
    if args.dry_run:
        print(f"Ready to post {path.name} ({path.stat().st_size} bytes) in {channel_id}, then reply with its card")
        return 0

    origin = validate_viewer_origin(_require_value("ROWSIDE_PUBLIC_ORIGIN", environment))
    bot_token = _require_value("SLACK_BOT_TOKEN", environment)
    if not bot_token.startswith("xoxb-"):
        raise ValueError("SLACK_BOT_TOKEN must be a bot token")
    client = client_factory(token=bot_token)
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
    thread_ts, message_ts = _post_file_card_reply(
        client,
        channel_id,
        file_id,
        file_info,
        path.name,
        origin,
        pending,
        card_record=card_record,
        share_retry_delays=share_retry_delays,
    )
    write_record(card_record, {**pending, "state": "posted", "thread_ts": thread_ts, "message_ts": message_ts})
    print(f"Posted {path.name} and its card in {channel_id}; file ID: {file_id}")
    return 0


def run_post_db_card(
    argv: Sequence[str] | None = None,
    *,
    root: Path | None = None,
    client_factory: SlackClientFactory = WebClient,
    prog: str = "rowside post-card db",
) -> int:
    """Post a synthetic database-reader Item Work Object card to Slack.

    Resolves `.env` and posting records relative to `root` (or `Path.cwd()`).
    When no `channel_id` argument is passed, falls back to the last recorded
    database-card or file-card channel. `--dry-run` validates the channel ID
    and `ROWSIDE_PUBLIC_ORIGIN` and returns `0` without checking
    `SLACK_BOT_TOKEN`, writing records, or calling Slack. Otherwise posts via
    `client_factory(token=...)`, persists `pending` then `posted` local state
    without storing credentials, and returns `0`.

    Raises:
        ValueError: If an explicit `--env-file` does not exist or has legacy
            settings, or if the channel ID, `ROWSIDE_PUBLIC_ORIGIN`, or
            `SLACK_BOT_TOKEN` is missing or invalid.
        RuntimeError: If Slack rejects `chat.postMessage` or omits a string `ts`.
    """
    base_root = root if root is not None else Path.cwd()
    parser = argparse.ArgumentParser(prog=prog, description="Post a synthetic database-reader Work Object card")
    parser.add_argument("channel_id", nargs="?", help="Channel ID; defaults to the last demo-card channel")
    parser.add_argument("--dry-run", action="store_true", help="Show the destination without contacting Slack")
    parser.add_argument("--repost", action="store_true", help=argparse.SUPPRESS)
    parser.add_argument("--env-file", type=Path, help="Use only this profile's Slack and Rowside values")
    args = parser.parse_args(argv)
    environment = load_environment(base_root, args.env_file)
    record_root = runtime_path(base_root, environment, "ROWSIDE_POST_RECORD_DIRECTORY", DEFAULT_POST_RECORD_DIRECTORY)
    file_record = record_root / _FILE_CARD_RECORD_NAME
    db_record = record_root / _DB_CARD_RECORD_NAME
    channel_id = _db_channel_id(args.channel_id, db_record, file_record)
    origin = environment.get("ROWSIDE_PUBLIC_ORIGIN") or ""
    url = database_reader_entity_url(origin)
    if args.dry_run:
        print(f"Ready to post the synthetic SQL Reader card in {channel_id}: {url}")
        return 0
    token = environment.get("SLACK_BOT_TOKEN") or ""
    if not token.startswith("xoxb-"):
        raise ValueError("A Rowside Slack bot token is required")
    metadata = database_reader_card_metadata(origin)
    previous_posts = previous_message_timestamps(db_record, channel_id)
    pending: dict[str, Any] = {
        "state": "pending",
        "channel_id": channel_id,
        "url": url,
        "previous_message_timestamps": previous_posts,
    }
    write_record(db_record, pending)
    try:
        posted = client_factory(token=token).chat_postMessage(
            channel=channel_id,
            text="Open the Rowside SQL Reader for synthetic demo data",
            metadata=metadata,
            mrkdwn=False,
        )
    except SlackApiError as error:
        code = error.response.get("error", "unknown_error")
        raise RuntimeError(f"Slack could not post the database reader card: {code}") from None
    timestamp = posted.get("ts")
    if not isinstance(timestamp, str):
        raise RuntimeError("Slack did not confirm the card timestamp; inspect the channel before retrying")
    write_record(db_record, {**pending, "state": "posted", "message_ts": timestamp})
    print(f"Posted the synthetic database reader card in {channel_id}.")
    return 0


def _file_channel_id(argument: str | None, card_record: Path) -> str:
    candidate = argument
    if candidate is None:
        for path in (card_record, *(_upload_record_path(card_record, item) for item in FileFormat)):
            value = read_record(path).get("channel_id")
            if isinstance(value, str):
                candidate = value
                break
    return _require_channel_id(candidate)


def _db_channel_id(argument: str | None, db_record: Path, file_record: Path) -> str:
    candidate = argument
    if candidate is None:
        for path in (db_record, file_record):
            value = read_record(path).get("channel_id")
            if isinstance(value, str):
                candidate = value
                break
    return _require_channel_id(candidate)


def _require_channel_id(candidate: str | None) -> str:
    if candidate is None or re.fullmatch(r"[CG][A-Z0-9]+", candidate) is None:
        raise ValueError("Pass a Slack channel ID beginning with C or G")
    return candidate


def _upload_fixture(client: Any, channel_id: str, path: Path) -> tuple[str, dict[str, Any]]:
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


def _post_file_card_reply(
    client: Any,
    channel_id: str,
    file_id: str,
    file_info: dict[str, Any],
    filename: str,
    origin: str,
    pending: dict[str, Any],
    *,
    card_record: Path,
    share_retry_delays: Sequence[float],
) -> tuple[str, str]:
    thread_ts = _uploaded_thread_ts(client, file_id, channel_id, file_info, share_retry_delays=share_retry_delays)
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


def _uploaded_thread_ts(
    client: Any,
    file_id: str,
    channel_id: str,
    uploaded_file: dict[str, Any],
    *,
    share_retry_delays: Sequence[float],
) -> str | None:
    timestamp = _file_share_ts(uploaded_file, channel_id)
    if timestamp is not None:
        return timestamp
    for delay in share_retry_delays:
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


def _upload_record_path(card_record: Path, file_format: FileFormat) -> Path:
    return card_record.parent / f"example-{file_format.value}-upload.json"


def _previous_file_ids(path: Path, channel_id: str) -> list[str]:
    record = read_record(path)
    if record.get("channel_id") != channel_id:
        return []
    history = record.get("previous_file_ids")
    previous = [value for value in history if isinstance(value, str)] if isinstance(history, list) else []
    file_id = record.get("file_id")
    if isinstance(file_id, str):
        previous.append(file_id)
    return previous


def _require_value(name: str, environment: dict[str, str]) -> str:
    value = environment.get(name)
    if not isinstance(value, str) or not value:
        raise ValueError(f"{name} is required")
    return value


def _file_share_ts(file: dict[str, Any], channel_id: str) -> str | None:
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
