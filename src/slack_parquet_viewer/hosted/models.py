"""Return Slack file details without host paths or credentials."""

from pydantic import BaseModel, ConfigDict, Field


class ViewerSourceInfo(BaseModel):
    """Identify the Parquet file assigned to the viewer session."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    filename: str = Field(min_length=1)
    size_bytes: int = Field(gt=0)
