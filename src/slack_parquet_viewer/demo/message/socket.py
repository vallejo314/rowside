"""Start the local Socket Mode trial without connecting during import."""

import os

from dotenv import dotenv_values
from slack_bolt.adapter.socket_mode import SocketModeHandler

from slack_parquet_viewer.demo.message.bolt import create_demo_app


def main() -> None:
    """Load local credentials and listen for explicit example-data actions.

    The listener starts only when this entry point is called. Missing tokens
    stop startup before a connection attempt.
    """
    bot_token, app_token = load_socket_tokens()
    SocketModeHandler(create_demo_app(bot_token), app_token).start()  # type: ignore[no-untyped-call]


def load_socket_tokens() -> tuple[str, str]:
    """Read runtime tokens without exporting the file's OAuth client settings.

    Exporting OAuth settings makes Bolt switch to installation-store authorization.

    Returns:
        Bot and app tokens, with process environment values taking precedence over .env.

    Raises:
        ValueError: If either runtime token is missing or empty.
    """
    settings = dotenv_values(".env")
    bot_token = os.environ.get("SLACK_BOT_TOKEN", settings.get("SLACK_BOT_TOKEN"))
    app_token = os.environ.get("SLACK_APP_TOKEN", settings.get("SLACK_APP_TOKEN"))
    if not bot_token:
        raise ValueError("SLACK_BOT_TOKEN is required")
    if not app_token:
        raise ValueError("SLACK_APP_TOKEN is required")
    return bot_token, app_token


if __name__ == "__main__":
    main()
