"""Public file metadata model (`ViewerSourceInfo`) safe to return to the browser viewer.

Exposes filename, size, and reader format while keeping host paths and Slack
credentials strictly server-side.
"""

from pydantic import BaseModel, ConfigDict, Field

from rowside.domain.source_reader import FileReader


class ViewerSourceInfo(BaseModel):
    """Identify the file assigned to the viewer session."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    filename: str = Field(min_length=1)
    size_bytes: int = Field(gt=0)
    reader: FileReader
