"""Typed Slack channel ID and message timestamp models for modal interactions.

Defines `SlackChannelId`, `SlackMessageTs`, and `SourceContext` so non-empty
channel and message identifiers pass unchanged across Slack modal submissions.
"""

from typing import NewType

from pydantic import BaseModel, Field

SlackChannelId = NewType("SlackChannelId", str)
SlackMessageTs = NewType("SlackMessageTs", str)


class SourceContext(BaseModel):
    """Carry nonempty Slack identifiers unchanged through modal submission."""

    channel_id: SlackChannelId = Field(min_length=1)
    message_ts: SlackMessageTs = Field(min_length=1)
