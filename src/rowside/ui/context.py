"""Slack identifiers carried between interaction requests."""

from typing import NewType

from pydantic import BaseModel, Field

SlackChannelId = NewType("SlackChannelId", str)
SlackMessageTs = NewType("SlackMessageTs", str)


class SourceContext(BaseModel):
    """Carry nonempty Slack identifiers unchanged through modal submission."""

    channel_id: SlackChannelId = Field(min_length=1)
    message_ts: SlackMessageTs = Field(min_length=1)
