"""Handle the message shortcut and confirmed example-data post.

No message is posted until the user submits the explicit confirmation modal.
"""

import json
from collections.abc import Callable
from threading import Lock
from typing import Any, cast

from pydantic import BaseModel, Field, ValidationError
from slack_bolt import App
from slack_sdk import WebClient

from slack_parquet_viewer.demo.confirm import confirmation_view
from slack_parquet_viewer.demo.preview import render_example_preview
from slack_parquet_viewer.demo.sample import example_inspection
from slack_parquet_viewer.ui.context import SlackChannelId, SlackMessageTs, SourceContext


class _Channel(BaseModel):
    id: SlackChannelId = Field(min_length=1)


class _Message(BaseModel):
    ts: SlackMessageTs = Field(min_length=1)


class _Shortcut(BaseModel):
    trigger_id: str = Field(min_length=1)
    channel: _Channel
    message: _Message


class _View(BaseModel):
    id: str = Field(min_length=1)
    private_metadata: str


class _Submission(BaseModel):
    view: _View


def create_demo_app(bot_token: str) -> App:
    """Register handlers that post example data only after confirmation.

    Duplicate modal submissions are ignored within this process.

    Args:
        bot_token: Token used by Bolt for Slack API calls.

    Returns:
        A Bolt app with shortcut and modal handlers registered.

    Raises:
        ValueError: If OAuth environment settings replace bot-token authorization.
    """
    app = App(token=bot_token)
    if app.oauth_flow is not None:
        raise ValueError("OAuth settings cannot be used by the single-workspace Socket Mode demo")
    submitted_views: set[str] = set()
    submission_lock = Lock()

    @app.shortcut("preview_parquet")
    def open_preview(ack: Callable[[], Any], body: dict[str, Any], client: WebClient) -> None:
        ack()
        try:
            shortcut = _Shortcut.model_validate(body)
        except ValidationError:
            return
        client.views_open(
            trigger_id=shortcut.trigger_id,
            view=confirmation_view(shortcut.channel.id, shortcut.message.ts),
        )

    @app.view("post_synthetic_preview")
    def post_preview(ack: Callable[[], Any], body: dict[str, Any], client: WebClient) -> None:
        ack()
        try:
            submission = _Submission.model_validate(body)
            source = SourceContext.model_validate(json.loads(submission.view.private_metadata))
        except (ValidationError, ValueError, TypeError):
            return
        with submission_lock:
            if submission.view.id in submitted_views:
                return
            submitted_views.add(submission.view.id)
        file_info, query_result = example_inspection()
        payload = render_example_preview(file_info, query_result)
        try:
            client.chat_postMessage(
                channel=source.channel_id,
                thread_ts=source.message_ts,
                text=cast(str, payload["text"]),
                blocks=cast(list[dict[str, Any]], payload["blocks"]),
            )
        except Exception:
            with submission_lock:
                submitted_views.discard(submission.view.id)
            raise

    return app
