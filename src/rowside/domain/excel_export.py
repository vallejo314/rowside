"""Excel export budget constants and user-safe rejection models.

Maps bounded Excel export failures (`ExcelExportReason`, `ExcelExportError`,
`ExcelExportFailure`) to server-owned messages and HTTP status codes without
exposing cell values or host paths.
"""

from enum import StrEnum
from typing import Literal

from pydantic import BaseModel, ConfigDict

from rowside.domain.excel_limits import MAX_EXCEL_COLUMNS as MAX_EXCEL_COLUMNS
from rowside.domain.excel_limits import MAX_EXCEL_ROWS as MAX_EXCEL_ROWS
from rowside.domain.worker_limits import MIB

MAX_EXCEL_CELLS = 500_000
MAX_EXCEL_CONTENT_BYTES = 16 * MIB
MAX_EXCEL_CELL_CHARACTERS = 32_767
MAX_EXCEL_HEADER_CHARACTERS = 255


class ExcelExportReason(StrEnum):
    """Identify a supported, safe-to-display workbook rejection."""

    CELL_COUNT = "cell_count"
    CONTENT_SIZE = "content_size"
    CELL_LENGTH = "cell_length"
    HEADER = "header"
    CHARACTERS = "characters"
    DIMENSIONS = "dimensions"
    RESOURCES = "resources"


class ExcelExportError(ValueError):
    """Reject a workbook without exposing source values or host paths."""

    def __init__(self, reason: ExcelExportReason) -> None:
        """Select a public message from a server-owned reason."""
        self.reason = reason
        super().__init__(_MESSAGES[reason])

    @property
    def status_code(self) -> Literal[413, 422]:
        """Return `413` for capacity rejections (`CELL_COUNT`, `CONTENT_SIZE`, `RESOURCES`) and `422` otherwise."""
        if self.reason in (ExcelExportReason.CELL_COUNT, ExcelExportReason.CONTENT_SIZE, ExcelExportReason.RESOURCES):
            return 413
        return 422


class ExcelExportFailure(BaseModel):
    """Carry a validated export reason across the private supervisor API."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    code: Literal["excel_export_rejected"] = "excel_export_rejected"
    reason: ExcelExportReason


_MESSAGES = {
    ExcelExportReason.CELL_COUNT: (
        f"Excel export supports at most {MAX_EXCEL_CELLS:,} cells, including headers. "
        "Narrow the query or use CSV or Parquet."
    ),
    ExcelExportReason.CONTENT_SIZE: (
        f"Excel export supports at most {MAX_EXCEL_CONTENT_BYTES // MIB} MiB of cell content. "
        "Narrow the query or use CSV or Parquet."
    ),
    ExcelExportReason.CELL_LENGTH: (
        f"An Excel cell supports at most {MAX_EXCEL_CELL_CHARACTERS:,} characters. "
        "Shorten the values or use CSV or Parquet."
    ),
    ExcelExportReason.HEADER: (
        f"Excel table headers must contain at most {MAX_EXCEL_HEADER_CHARACTERS} characters. Use shorter SQL aliases."
    ),
    ExcelExportReason.CHARACTERS: "This result contains characters Excel cannot represent. Use CSV or Parquet.",
    ExcelExportReason.DIMENSIONS: (
        "This result exceeds Excel's worksheet dimensions. Narrow the query or use CSV or Parquet."
    ),
    ExcelExportReason.RESOURCES: (
        "Excel export exceeded the worker's file or scratch limits. Narrow the query or use CSV or Parquet."
    ),
}
