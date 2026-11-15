"""Read and write local records used by the demo card commands."""

import json
from pathlib import Path
from typing import Any


def read_record(path: Path) -> dict[str, Any]:
    """Ignore missing, unreadable, malformed, or non-object records."""
    try:
        record: Any = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    return record if isinstance(record, dict) else {}


def write_record(path: Path, record: dict[str, Any]) -> None:
    """Write indented UTF-8 JSON, creating parent directories as needed."""
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(record, indent=2) + "\n", encoding="utf-8")


def previous_message_timestamps(path: Path, channel_id: str) -> list[str]:
    """Read confirmed card history for the selected channel."""
    record = read_record(path)
    if record.get("channel_id") != channel_id:
        return []
    history = record.get("previous_message_timestamps")
    previous = [value for value in history if isinstance(value, str)] if isinstance(history, list) else []
    message_ts = record.get("message_ts")
    if record.get("state") == "posted" and isinstance(message_ts, str):
        previous.append(message_ts)
    return previous
