"""Local JSON record helpers (`read_record`, `write_record`, `previous_message_timestamps`) for demo card scripts.

Persists posted Slack card metadata locally so repeated demo commands can track
prior confirmed message timestamps per channel.
"""

import json
from pathlib import Path
from typing import Any


def read_record(path: Path) -> dict[str, Any]:
    """Read a UTF-8 JSON object from `path`, returning `{}` if missing, unreadable, malformed, or not a dict."""
    try:
        record: Any = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    return record if isinstance(record, dict) else {}


def write_record(path: Path, record: dict[str, Any]) -> None:
    """Write `record` as indented UTF-8 JSON with a trailing newline, creating parent directories as needed."""
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(record, indent=2) + "\n", encoding="utf-8")


def previous_message_timestamps(path: Path, channel_id: str) -> list[str]:
    """Return confirmed message timestamps recorded at `path` for `channel_id`.

    Includes string entries from `previous_message_timestamps` plus `message_ts`
    when `state == "posted"`. Returns `[]` if the record is missing or belongs
    to a different channel.
    """
    record = read_record(path)
    if record.get("channel_id") != channel_id:
        return []
    history = record.get("previous_message_timestamps")
    previous = [value for value in history if isinstance(value, str)] if isinstance(history, list) else []
    message_ts = record.get("message_ts")
    if record.get("state") == "posted" and isinstance(message_ts, str):
        previous.append(message_ts)
    return previous
