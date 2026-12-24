"""Parsed Slack Work Object open-event model (`WorkObjectOpen`).

Captures actor, entity, and Slack message coordinates from a signed
`entity_details_requested` payload without granting source access.
"""

from pydantic import BaseModel, ConfigDict, Field

from rowside.domain.viewer_launch import (
    MAX_SLACK_TIMESTAMP_CHARACTERS,
    SLACK_TIMESTAMP_PATTERN,
    SlackThread,
    ViewerLaunchContext,
    ViewMessage,
)


class WorkObjectOpen(BaseModel):
    """Carry a Work Object actor and entity without granting file access."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    team_id: str = Field(min_length=1)
    user_id: str = Field(min_length=1)
    entity_id: str = Field(min_length=1)
    entity_type: str = Field(min_length=1)
    entity_url: str = Field(min_length=1)
    channel_id: str | None = Field(default=None, min_length=1)
    message_ts: str | None = Field(
        default=None, pattern=SLACK_TIMESTAMP_PATTERN, max_length=MAX_SLACK_TIMESTAMP_CHARACTERS
    )
    thread_ts: str | None = Field(
        default=None, pattern=SLACK_TIMESTAMP_PATTERN, max_length=MAX_SLACK_TIMESTAMP_CHARACTERS
    )
    trigger_id: str = Field(min_length=1)

    def launch_context(self, *, shared_view_id: str | None = None) -> ViewerLaunchContext:
        """Build a `ViewerLaunchContext` preserving the clicked message and root sharing thread.

        Populates `thread` (using `thread_ts` when present, else `message_ts`)
        and `message` only when both `channel_id` and `message_ts` are set.
        """
        thread = (
            SlackThread(channel_id=self.channel_id, thread_ts=self.thread_ts or self.message_ts)
            if self.channel_id and self.message_ts
            else None
        )
        message = (
            ViewMessage(channel_id=self.channel_id, message_ts=self.message_ts)
            if self.channel_id and self.message_ts
            else None
        )
        return ViewerLaunchContext(thread=thread, message=message, shared_view_id=shared_view_id)
