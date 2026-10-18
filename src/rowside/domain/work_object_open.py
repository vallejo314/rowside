"""Represent actor and entity fields from a Work Object open event."""

from pydantic import BaseModel, ConfigDict, Field


class WorkObjectOpen(BaseModel):
    """Carry a Work Object actor and entity without granting file access."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    team_id: str = Field(min_length=1)
    user_id: str = Field(min_length=1)
    entity_id: str = Field(min_length=1)
    entity_type: str = Field(min_length=1)
    entity_url: str = Field(min_length=1)
    channel_id: str | None = Field(default=None, min_length=1)
    message_ts: str | None = Field(default=None, min_length=1)
    thread_ts: str | None = Field(default=None, pattern=r"^[0-9]+\.[0-9]+$", max_length=32)
    trigger_id: str = Field(min_length=1)
