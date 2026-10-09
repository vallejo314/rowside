"""Start the local Socket Mode trial without connecting during import."""

import os

from dotenv import load_dotenv
from slack_bolt.adapter.socket_mode import SocketModeHandler

from slack_parquet_viewer.demo.bolt import create_demo_app


def main() -> None:
    """Load local credentials and listen for explicit example-data actions.

    The listener starts only when this entry point is called. Missing tokens
    stop startup before a connection attempt.
    """
    load_dotenv(override=False)
    bot_token = os.environ["SLACK_BOT_TOKEN"]
    app_token = os.environ["SLACK_APP_TOKEN"]
    SocketModeHandler(create_demo_app(bot_token), app_token).start()  # type: ignore[no-untyped-call]


if __name__ == "__main__":
    main()
