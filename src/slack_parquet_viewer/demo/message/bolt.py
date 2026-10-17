"""Handle the message shortcut and confirmed example-data post.

No message is posted until the user submits the explicit confirmation modal.
"""

import json
from collections.abc import Callable
from threading import Lock
from time import monotonic
from typing import Any, cast

from cachetools import TTLCache
from pydantic import BaseModel, Field, ValidationError
from slack_bolt import App
from slack_sdk import WebClient

from slack_parquet_viewer.demo.message.confirm import confirmation_view
from slack_parquet_viewer.demo.message.preview import render_example_preview
from slack_parquet_viewer.demo.message.sample import example_inspection
from slack_parquet_viewer.ui.context import SlackChannelId, SlackMessageTs, SourceContext

_MAX_SUBMITTED_VIEWS = 1024
_SUBMISSION_TTL_SECONDS = 300


def create_demo_app(bot_token: str) -> App:
    """Register handlers that post example data only after confirmation.

    Active submissions are deduplicated until they finish. The process remembers
    up to 1024 successful submissions for five minutes.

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
    submitted_views: TTLCache[str, None] = TTLCache(
        maxsize=_MAX_SUBMITTED_VIEWS, ttl=_SUBMISSION_TTL_SECONDS, timer=monotonic
    )
    active_views: set[str] = set()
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
            if submission.view.id in active_views or submission.view.id in submitted_views:
                return
            active_views.add(submission.view.id)
        try:
            file_info, query_result = example_inspection()
            payload = render_example_preview(file_info, query_result)
            client.chat_postMessage(
                channel=source.channel_id,
                thread_ts=source.message_ts,
                text=cast(str, payload["text"]),
                blocks=cast(list[dict[str, Any]], payload["blocks"]),
            )
            with submission_lock:
                submitted_views[submission.view.id] = None
        finally:
            with submission_lock:
                active_views.remove(submission.view.id)

    return app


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
