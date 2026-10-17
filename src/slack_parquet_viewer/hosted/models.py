"""Return Slack file details without host paths or credentials."""

from pydantic import BaseModel, ConfigDict, Field

from slack_parquet_viewer.domain.source_reader import FileReader


class ViewerSourceInfo(BaseModel):
    """Identify the file assigned to the viewer session."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    filename: str = Field(min_length=1)
    size_bytes: int = Field(gt=0)
    reader: FileReader
