"""Preview shared-view thread replies locally without sending Slack messages."""

from collections import OrderedDict
from typing import Any

from slack_parquet_viewer.domain.saved_view import SavedView
from slack_parquet_viewer.domain.viewer_launch import SlackThread, ViewMessage
from slack_parquet_viewer.slack.shared_views import shared_card_metadata


class DemoViewPublisher:
    """Keep a bounded preview of replies created by the current demo process."""

    def __init__(self) -> None:
        """Start with an empty synthetic thread."""
        self.replies: OrderedDict[str, dict[str, Any]] = OrderedDict()
        self._sequence = 1

    async def post(self, view: SavedView, thread: SlackThread, operation_id: str) -> ViewMessage:
        """Record the same public card payload the Slack publisher would send."""
        self._sequence += 1
        message = ViewMessage(channel_id=thread.channel_id, message_ts=f"{self._sequence}.0")
        self.replies[view.id] = {
            "channel": thread.channel_id,
            "thread_ts": thread.thread_ts,
            "ts": message.message_ts,
            "text": f"Open shared view: {view.name}",
            "metadata": shared_card_metadata("https://demo.invalid", view),
            "viewer_path": f"/?shared_view={view.id}",
        }
        if len(self.replies) > 100:
            self.replies.popitem(last=False)
        return message

    async def rename(self, view: SavedView, message: ViewMessage) -> None:
        """Refresh an existing preview without adding a reply."""
        if view.id in self.replies:
            self.replies[view.id].update(
                text=f"Open shared view: {view.name}", metadata=shared_card_metadata("https://demo.invalid", view)
            )
