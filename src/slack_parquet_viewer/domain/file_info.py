"""Describe a source file separately from the rows displayed for it."""

from pydantic import BaseModel, ConfigDict, Field

from slack_parquet_viewer.domain.schema import Column

MAX_PREVIEW_FILE_BYTES = 25 * 1024 * 1024  # Provisional 25 MiB Slack file-size cap.


class FileInfo(BaseModel):
    """Carry information about a file independently of query output.

    Attributes:
        filename: Display name of the source file.
        size_bytes: Size of the source file, before any query runs.
        row_count: Full-file count when available; never the displayed-row count.
        columns: Complete ordered schema, even when a query selects fewer columns.
    """

    model_config = ConfigDict(frozen=True)

    filename: str = Field(min_length=1)
    size_bytes: int = Field(ge=0)
    row_count: int | None = Field(default=None, ge=0)
    columns: tuple[Column, ...]
