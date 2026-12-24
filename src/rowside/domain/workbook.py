"""Excel workbook catalog, preview, selection, inspection, and error models.

Defines budget constants, inclusive 1-based `CellRectangle` coordinates, strict
transport schemas, and user-safe `WorkbookError` categories with HTTP status
mapping.
"""

from typing import Literal, Self

from pydantic import BaseModel, ConfigDict, Field, model_validator

from rowside.domain.excel_limits import MAX_EXCEL_COLUMNS as MAX_EXCEL_COLUMNS
from rowside.domain.excel_limits import MAX_EXCEL_ROWS as MAX_EXCEL_ROWS
from rowside.domain.query_result import CellValue
from rowside.domain.schema import Column

MAX_DATASET_CELLS = 500_000
MAX_DATASET_BYTES = 16 * 1024 * 1024
MAX_DATASET_COLUMNS = 200
MAX_DATASETS = 8
MAX_SHEET_ID_CHARACTERS = 20
MAX_REGISTRY_CELLS = 1_000_000
MAX_REGISTRY_BYTES = 32 * 1024 * 1024
WORKBOOK_IMPORT_TIMEOUT = 60.0
WORKBOOK_PREVIEW_TIMEOUT = 10.0
FORMULA_CACHE_NOTICE = "Uses saved formula results. Recalculate and save the workbook before uploading."
DATASET_ID_PATTERN = r"^[0-9a-f]{32}$"
SHEET_ID_PATTERN = r"^[0-9]+$"


class WorkbookModel(BaseModel):
    """Reject unexpected fields at each workbook boundary."""

    model_config = ConfigDict(extra="forbid", frozen=True)


class CellRectangle(WorkbookModel):
    """Keep inclusive, one-based Excel coordinates."""

    top: int = Field(ge=1, le=MAX_EXCEL_ROWS)
    left: int = Field(ge=1, le=MAX_EXCEL_COLUMNS)
    bottom: int = Field(ge=1, le=MAX_EXCEL_ROWS)
    right: int = Field(ge=1, le=MAX_EXCEL_COLUMNS)

    @model_validator(mode="after")
    def validate_order(self) -> Self:
        """Require a rectangle whose endpoints are in reading order."""
        if self.bottom < self.top or self.right < self.left:
            raise ValueError("Range endpoints must be in reading order")
        return self

    @property
    def width(self) -> int:
        """Return the number of selected columns."""
        return self.right - self.left + 1

    @property
    def height(self) -> int:
        """Return the number of selected rows."""
        return self.bottom - self.top + 1

    @property
    def cells(self) -> int:
        """Count selected cells, including blanks."""
        return self.width * self.height

    def intersects(self, other: "CellRectangle") -> bool:
        """Report whether two inclusive rectangles share a cell."""
        return not (
            self.bottom < other.top or other.bottom < self.top or self.right < other.left or other.right < self.left
        )


class WorkbookTable(WorkbookModel):
    """Identify a native Table and its declared data boundaries."""

    name: str = Field(min_length=1, max_length=255)
    rectangle: CellRectangle
    columns: tuple[str, ...]
    header_rows: int = Field(ge=0, le=1)
    totals_rows: int = Field(ge=0, le=1)


class WorkbookSheet(WorkbookModel):
    """Describe one worksheet without treating used dimensions as a table."""

    sheet_id: str = Field(pattern=SHEET_ID_PATTERN, max_length=MAX_SHEET_ID_CHARACTERS)
    name: str = Field(min_length=1, max_length=255)
    hidden: bool
    tables: tuple[WorkbookTable, ...]


class WorkbookCatalog(WorkbookModel):
    """List discoverable worksheets and the saved-results caveat."""

    sheets: tuple[WorkbookSheet, ...]
    notice: str = FORMULA_CACHE_NOTICE


class WorkbookPreviewRequest(WorkbookModel):
    """Request a bounded source window independently of the selected range."""

    sheet_id: str = Field(pattern=SHEET_ID_PATTERN, max_length=MAX_SHEET_ID_CHARACTERS)
    top: int = Field(default=1, ge=1, le=MAX_EXCEL_ROWS)
    left: int = Field(default=1, ge=1, le=MAX_EXCEL_COLUMNS)
    rows: int = Field(default=50, ge=1, le=50)
    columns: int = Field(default=20, ge=1, le=20)


class WorkbookPreviewCell(WorkbookModel):
    """Show a source value with formula and truncation indicators."""

    value: CellValue
    formula: bool = False
    missing_cache: bool = False
    error: bool = False
    truncated: bool = False


class WorkbookPreview(WorkbookModel):
    """Preserve coordinates and blanks in a small worksheet window."""

    rectangle: CellRectangle
    rows: tuple[tuple[WorkbookPreviewCell, ...], ...]
    merges: tuple[CellRectangle, ...]


class WorkbookSelection(WorkbookModel):
    """Choose either a native Table or one explicit cell rectangle."""

    sheet_id: str = Field(pattern=SHEET_ID_PATTERN, max_length=MAX_SHEET_ID_CHARACTERS)
    table_name: str | None = Field(default=None, min_length=1, max_length=255)
    rectangle: CellRectangle | None = None
    has_headers: bool = True

    @model_validator(mode="after")
    def validate_choice(self) -> Self:
        """Require exactly one selection source."""
        if (self.table_name is None) == (self.rectangle is None):
            raise ValueError("Choose a Table or a rectangle")
        return self


class WorkbookInspection(WorkbookModel):
    """Describe a fully inspected selection before the user confirms it."""

    sheet_name: str
    rectangle: CellRectangle
    columns: tuple[Column, ...]
    row_count: int = Field(ge=0)
    warnings: tuple[str, ...]


class WorkbookDataset(WorkbookInspection):
    """Return a stable dataset handle and its fully inspected schema."""

    dataset_id: str = Field(pattern=DATASET_ID_PATTERN)


type WorkbookFailureReason = Literal[
    "invalid_workbook",
    "limit",
    "invalid_selection",
    "missing_cache",
    "cell_error",
    "merged_cells",
    "expired_dataset",
    "selection_required",
]


class WorkbookFailure(WorkbookModel):
    """Carry an application-generated workbook failure across transports."""

    kind: Literal["excel_import"] = "excel_import"
    reason: WorkbookFailureReason
    detail: str = Field(min_length=1, max_length=1024)


class WorkbookError(ValueError):
    """Report a safe workbook failure without parser paths or raw exceptions."""

    def __init__(self, reason: WorkbookFailureReason, detail: str) -> None:
        """Keep the public failure fields together."""
        self.failure = WorkbookFailure(reason=reason, detail=detail)
        super().__init__(detail)

    @property
    def status_code(self) -> int:
        """Map `expired_dataset` to `410`, `limit` to `413`, `invalid_workbook` to `415`, and other reasons to `422`."""
        if self.failure.reason == "expired_dataset":
            return 410
        if self.failure.reason == "limit":
            return 413
        if self.failure.reason == "invalid_workbook":
            return 415
        return 422
