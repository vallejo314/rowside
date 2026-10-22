"""Post one synthetic database-reader Item card when explicitly invoked."""

import argparse
import json
import re
from pathlib import Path
from typing import Any

from slack_sdk import WebClient
from slack_sdk.errors import SlackApiError

from rowside.runtime_environment import load_environment, runtime_path
from rowside.slack.db_reader_card import database_reader_card_metadata
from rowside.slack.work_object_details import database_reader_entity_url

ROOT = Path(__file__).resolve().parent.parent
_FILE_CARD_RECORD = ROOT / ".tools" / "rowside" / "example-file-card.json"
_DB_CARD_RECORD = ROOT / ".tools" / "rowside" / "example-db-card.json"


def main(argv: list[str] | None = None) -> None:
    """Post a Rowside Item card only after the caller chooses a channel."""
    parser = argparse.ArgumentParser(
        prog="pixi run post-example-card db", description="Post a synthetic database-reader Work Object card"
    )
    parser.add_argument("channel_id", nargs="?", help="Channel ID; defaults to the last demo-card channel")
    parser.add_argument("--dry-run", action="store_true", help="Show the destination without contacting Slack")
    parser.add_argument("--repost", action="store_true", help=argparse.SUPPRESS)
    parser.add_argument("--env-file", type=Path, help="Use only this profile's Slack and Rowside values")
    args = parser.parse_args(argv)
    environment = load_environment(ROOT, args.env_file)
    record_root = runtime_path(ROOT, environment, "ROWSIDE_POST_RECORD_DIRECTORY", ".tools/rowside")
    file_record = record_root / _FILE_CARD_RECORD.name
    db_record = record_root / _DB_CARD_RECORD.name
    channel_id = _channel_id(args.channel_id, db_record, file_record)
    origin = environment.get("ROWSIDE_PUBLIC_ORIGIN") or ""
    url = database_reader_entity_url(origin)
    if args.dry_run:
        print(f"Ready to post the synthetic SQL Reader card in {channel_id}: {url}")
        return
    token = environment.get("SLACK_BOT_TOKEN") or ""
    if not token.startswith("xoxb-"):
        raise ValueError("A Rowside Slack bot token is required")
    metadata = database_reader_card_metadata(origin)
    previous_posts = _previous_posts(db_record, channel_id)
    pending: dict[str, Any] = {
        "state": "pending",
        "channel_id": channel_id,
        "url": url,
        "previous_message_timestamps": previous_posts,
    }
    _write_record(db_record, pending)
    try:
        posted = WebClient(token=token).chat_postMessage(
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
    _write_record(db_record, {**pending, "state": "posted", "message_ts": timestamp})
    print(f"Posted the synthetic database reader card in {channel_id}.")


def _channel_id(argument: str | None, db_record: Path, file_record: Path) -> str:
    """Use an explicit destination or the most recent demo-card channel."""
    candidate = argument
    if candidate is None:
        for path in (db_record, file_record):
            value = _read_record(path).get("channel_id")
            if isinstance(value, str):
                candidate = value
                break
    if candidate is None or re.fullmatch(r"[CG][A-Z0-9]+", candidate) is None:
        raise ValueError("Pass a Slack channel ID beginning with C or G")
    return candidate


def _previous_posts(path: Path, channel_id: str) -> list[str]:
    """Retain confirmed card timestamps without blocking another post."""
    record = _read_record(path)
    if record.get("channel_id") != channel_id:
        return []
    history = record.get("previous_message_timestamps")
    previous = [value for value in history if isinstance(value, str)] if isinstance(history, list) else []
    message_ts = record.get("message_ts")
    if record.get("state") == "posted" and isinstance(message_ts, str):
        previous.append(message_ts)
    return previous


def _read_record(path: Path) -> dict[str, Any]:
    """Use an ignored posting record only when it is valid JSON."""
    try:
        record: Any = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    return record if isinstance(record, dict) else {}


def _write_record(path: Path, record: dict[str, Any]) -> None:
    """Keep posting state private and outside tracked files."""
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(record, indent=2) + "\n", encoding="utf-8")


if __name__ == "__main__":
    main()
