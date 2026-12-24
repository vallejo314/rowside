"""Newline-delimited JSON protocol models for file workers.

Defines `WorkerStart`, `WorkerRequest` (discriminated by `kind`),
`WorkerErrorResponse`, `WorkerValuesResponse`, and `MAX_RESPONSE_BYTES` for
the stdin/stdout protocol between `ContainerWorkerSession` and the in-container
`serve` loop. All models freeze fields and reject unknown keys.
"""

from pathlib import Path
from typing import Annotated, Literal

from pydantic import BaseModel, ConfigDict, Field

from rowside.domain.export import ExportFormat
from rowside.domain.query_request import QueryRowRequest
from rowside.domain.query_session import (
    QueryApplyRequest,
    SnapshotExportRequest,
    SnapshotRowRequest,
    SnapshotValuesRequest,
)
from rowside.domain.row_block import MAX_BLOCK_RESPONSE_BYTES
from rowside.domain.source_reader import FileReader
from rowside.domain.string_filter import ValueOptionsResult
from rowside.domain.workbook import (
    DATASET_ID_PATTERN,
    WorkbookFailure,
    WorkbookPreviewRequest,
    WorkbookSelection,
)
from rowside.domain.worker_limits import WorkerLimits

MAX_RESPONSE_BYTES = MAX_BLOCK_RESPONSE_BYTES
type WorkerErrorCode = Literal[
    "response_too_large",
    "result_too_large",
    "unknown_result",
    "invalid_sql",
    "invalid_source",
    "invalid_export",
    "invalid_workbook",
]


class _WorkerModel(BaseModel):
    """Reject extra fields and freeze file-worker protocol records."""

    model_config = ConfigDict(extra="forbid", frozen=True)


class WorkerSource(_WorkerModel):
    """Bind a worker session to one caller-trusted file."""

    path: Path
    reader: FileReader


class WorkerStart(_WorkerModel):
    """Assign one data source and scratch directory to the child."""

    source: WorkerSource
    scratch_directory: Path
    export_directory: Path
    limits: WorkerLimits


class WorkerSchemaRequest(_WorkerModel):
    """Ask the assigned worker for its source schema."""

    kind: Literal["schema"] = "schema"
    dataset_id: str | None = Field(default=None, pattern=DATASET_ID_PATTERN)


class WorkerWorkbookCatalogRequest(_WorkerModel):
    """Discover worksheets and native Tables before choosing data."""

    kind: Literal["workbook_catalog"] = "workbook_catalog"


class WorkerWorkbookPreviewRequest(_WorkerModel):
    """Read a bounded coordinate window from the assigned workbook."""

    kind: Literal["workbook_preview"] = "workbook_preview"
    request: WorkbookPreviewRequest


class WorkerWorkbookInspectRequest(_WorkerModel):
    """Inspect types before consuming a dataset slot or committing a selection."""

    kind: Literal["workbook_inspect"] = "workbook_inspect"
    request: WorkbookSelection


class WorkerWorkbookImportRequest(_WorkerModel):
    """Create an immutable dataset without changing another card's selection."""

    kind: Literal["workbook_import"] = "workbook_import"
    request: WorkbookSelection


class WorkerQueryRunRequest(_WorkerModel):
    """Materialize one SQL SELECT and return its first row block."""

    kind: Literal["query_run"] = "query_run"
    request: QueryRowRequest


class WorkerQueryApplyRequest(_WorkerModel):
    """Import a selection and publish its query result together."""

    kind: Literal["query_apply"] = "query_apply"
    request: QueryApplyRequest


class WorkerSnapshotRowsRequest(_WorkerModel):
    """Ask the worker for a block from a stored SQL result."""

    kind: Literal["snapshot_rows"] = "snapshot_rows"
    request: SnapshotRowRequest


class WorkerSnapshotJsonRequest(_WorkerModel):
    """Ask the worker for formatted rows from a stored SQL result."""

    kind: Literal["snapshot_json"] = "snapshot_json"
    request: SnapshotRowRequest


class WorkerSnapshotExportRequest(_WorkerModel):
    """Ask the worker for a complete export in the selected format."""

    kind: Literal["snapshot_export"] = "snapshot_export"
    format: ExportFormat
    request: SnapshotExportRequest


class WorkerSnapshotValuesRequest(_WorkerModel):
    """Ask the worker for choices in one stored SQL result column."""

    kind: Literal["snapshot_values"] = "snapshot_values"
    request: SnapshotValuesRequest


class WorkerValuesResponse(_WorkerModel):
    """Carry complete choices or a text-filter fallback signal."""

    result: ValueOptionsResult


type WorkerRequest = Annotated[
    WorkerQueryRunRequest
    | WorkerQueryApplyRequest
    | WorkerSnapshotRowsRequest
    | WorkerSnapshotJsonRequest
    | WorkerSnapshotExportRequest
    | WorkerSnapshotValuesRequest
    | WorkerSchemaRequest
    | WorkerWorkbookCatalogRequest
    | WorkerWorkbookPreviewRequest
    | WorkerWorkbookInspectRequest
    | WorkerWorkbookImportRequest,
    Field(discriminator="kind"),
]


class WorkerErrorResponse(_WorkerModel):
    """Report a structured worker error (recoverable per-request, or fatal `invalid_source` on startup)."""

    kind: Literal["error"] = "error"
    code: WorkerErrorCode
    detail: str | None = None
    workbook_failure: WorkbookFailure | None = None
