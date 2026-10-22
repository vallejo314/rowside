"""Identify the Slack user and file assigned to a viewer session."""

from typing import Literal

from pydantic import BaseModel, ConfigDict, Field


class ViewerScope(BaseModel):
    """Identify the worker scope for one Slack user and file."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    team_id: str = Field(min_length=1)
    user_id: str = Field(min_length=1)
    file_id: str = Field(min_length=1)


class DatabaseViewerScope(BaseModel):
    """Identify a Slack user opening operator-configured database resources."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    kind: Literal["database"] = "database"
    team_id: str = Field(min_length=1)
    user_id: str = Field(min_length=1)
