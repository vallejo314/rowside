"""In-memory shared-view reply preview publisher (`DemoReply`, `DemoViewPublisher`) for the local demo.

Captures the same `shared_card_metadata` payloads that `SlackViewPublisher`
sends without contacting Slack, retaining up to 100 synthetic thread replies
per process.
"""

from collections import OrderedDict

from pydantic import BaseModel, ConfigDict

from rowside.domain.saved_view import SavedView
from rowside.domain.viewer_launch import SlackThread, ViewMessage
from rowside.slack.shared_views import shared_card_metadata

_MAX_REPLY_PREVIEWS = 100


class DemoReply(BaseModel):
    """Describe one synthetic reply shown by the local demo API."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    channel: str
    thread_ts: str
    ts: str
    text: str
    metadata: dict[str, object]
    viewer_path: str


class DemoViewPublisher:
    """Bounded in-memory publisher for synthetic shared-view thread replies.

    Retains at most 100 replies in insertion order (evicting the oldest on
    `post()`), using `"https://demo.invalid"` as the synthetic card origin and
    `"/?shared_view=<view.id>"` as the local preview path. Replies are keyed by
    `view.id`; `post()` accepts `operation_id` for protocol compatibility with
    `SlackViewPublisher`, and `rename()` ignores `message` and is a no-op if
    the view is absent or evicted.
    """

    def __init__(self) -> None:
        """Start with an empty synthetic thread."""
        self._replies: OrderedDict[str, DemoReply] = OrderedDict()
        self._sequence = 1

    def list_replies(self) -> list[DemoReply]:
        """Return retained replies in insertion order."""
        return list(self._replies.values())

    async def post(self, view: SavedView, thread: SlackThread, operation_id: str) -> ViewMessage:
        """Record the same public card payload the Slack publisher would send."""
        self._sequence += 1
        message = ViewMessage(channel_id=thread.channel_id, message_ts=f"{self._sequence}.0")
        self._replies[view.id] = DemoReply(
            channel=thread.channel_id,
            thread_ts=thread.thread_ts,
            ts=message.message_ts,
            text=f"Open shared view: {view.name}",
            metadata=shared_card_metadata("https://demo.invalid", view),
            viewer_path=f"/?shared_view={view.id}",
        )
        if len(self._replies) > _MAX_REPLY_PREVIEWS:
            self._replies.popitem(last=False)
        return message

    async def rename(self, view: SavedView, message: ViewMessage) -> None:
        """Refresh an existing preview without adding a reply."""
        if view.id in self._replies:
            self._replies[view.id] = self._replies[view.id].model_copy(
                update={
                    "text": f"Open shared view: {view.name}",
                    "metadata": shared_card_metadata("https://demo.invalid", view),
                }
            )
