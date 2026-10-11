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
    if record_path.exists():
        raise ValueError("An example upload is already recorded locally; inspect it before posting again")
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
    record_path.write_text(
        json.dumps({"file_id": file_id if isinstance(file_id, str) else None, "channel_id": channel_id}) + "\n",
        encoding="utf-8",
    )
    if not isinstance(file_id, str) or not file_id:
        raise RuntimeError("Slack upload returned no file ID; inspect Slack before trying again")
    print(f"Posted the generated Parquet file in {channel_id}; file ID: {file_id}")


if __name__ == "__main__":
    main()
