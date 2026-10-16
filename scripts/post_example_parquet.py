"""Post a generated Parquet fixture to one Slack development channel."""

import argparse
import json
import os
import re
from pathlib import Path

from dotenv import dotenv_values
from slack_sdk import WebClient
from slack_sdk.errors import SlackApiError

from slack_parquet_viewer.demo.fixture import DEFAULT_FIXTURE_PATH, write_example_parquet

_COMMENT = "Synthetic example orders for testing the Parquet viewer. No real Slack data is included."


def main() -> None:
    """Generate the fixture and share it in the requested channel.

    Raises:
        ValueError: If the channel or bot token is missing or malformed.
        RuntimeError: If Slack rejects the upload or omits the file ID.
    """
    parser = argparse.ArgumentParser(description="Post the generated Parquet fixture to Slack")
    parser.add_argument("channel_id", help="Encoded Slack channel ID where the development app is a member")
    parser.add_argument("--dry-run", action="store_true", help="Generate and inspect the fixture without posting")
    args = parser.parse_args()
    channel_id: str = args.channel_id
    if re.fullmatch(r"[CG][A-Z0-9]+", channel_id) is None:
        raise ValueError("Pass a Slack channel ID beginning with C or G")

    path = write_example_parquet(DEFAULT_FIXTURE_PATH)
    if args.dry_run:
        print(f"Ready to post {path.name} ({path.stat().st_size} bytes) in {channel_id}")
        return
    record_path = Path(".tools/example-parquet-upload.json")
    record_path.parent.mkdir(parents=True, exist_ok=True)
    previous_file_ids = _previous_file_ids(record_path, channel_id)
    token = os.environ.get("SLACK_BOT_TOKEN") or dotenv_values(".env").get("SLACK_BOT_TOKEN")
    if not isinstance(token, str) or not token.startswith("xoxb-"):
        raise ValueError("SLACK_BOT_TOKEN is required")
    client = WebClient(token=token)
    try:
        response = client.files_upload_v2(
            channel=channel_id,
            file=str(path),
            filename="example-orders.parquet",
            title="example-orders.parquet",
            initial_comment=_COMMENT,
        )
    except SlackApiError as error:
        code = error.response.get("error", "unknown_error")
        raise RuntimeError(f"Slack rejected the example upload: {code}") from None
    file_info = response.get("file")
    file_id = file_info.get("id") if isinstance(file_info, dict) else None
    if not isinstance(file_id, str) or not file_id:
        raise RuntimeError("Slack upload returned no file ID; inspect Slack before trying again")
    record: dict[str, object] = {"file_id": file_id, "channel_id": channel_id}
    if previous_file_ids:
        record["previous_file_ids"] = previous_file_ids
    record_path.write_text(json.dumps(record) + "\n", encoding="utf-8")
    print(f"Posted the generated Parquet file in {channel_id}; file ID: {file_id}")


def _previous_file_ids(record_path: Path, channel_id: str) -> list[str]:
    """Retain known upload IDs without blocking another fixture post."""
    if not record_path.is_file():
        return []
    try:
        record = json.loads(record_path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return []
    if not isinstance(record, dict) or record.get("channel_id") != channel_id:
        return []
    history = record.get("previous_file_ids")
    previous = [value for value in history if isinstance(value, str)] if isinstance(history, list) else []
    file_id = record.get("file_id")
    if isinstance(file_id, str) and file_id:
        previous.append(file_id)
    return previous


if __name__ == "__main__":
    main()
