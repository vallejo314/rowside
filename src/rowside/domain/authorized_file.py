"""Describe a Slack file checked with the requesting user's token."""

from pydantic import BaseModel, ConfigDict, Field

from rowside.domain.source_reader import FileReader
from rowside.domain.viewer_scope import ViewerScope


class AuthorizedSlackFile(BaseModel):
    """Carry file metadata and viewer scope without the Slack token."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    scope: ViewerScope
    filename: str = Field(min_length=1)
    size_bytes: int = Field(gt=0)
    reader: FileReader
