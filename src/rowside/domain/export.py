"""Export format definitions (`ExportFormat`, `ExportFileSpec`, `EXPORT_FILE_SPECS`) and re-exported worker limits.

Centralizes file extensions, HTTP media types, and `DEFAULT_PENDING_EXPORT_MIB`
for CSV, Parquet, and XLSX downloads.
"""

from dataclasses import dataclass
from typing import Literal

from rowside.domain.worker_limits import DEFAULT_DUCKDB_MEMORY_MIB as DEFAULT_DUCKDB_MEMORY_MIB
from rowside.domain.worker_limits import DEFAULT_EXPORT_TIMEOUT_SECONDS as DEFAULT_EXPORT_TIMEOUT_SECONDS
from rowside.domain.worker_limits import DEFAULT_MAX_EXPORT_MIB as DEFAULT_MAX_EXPORT_MIB
from rowside.domain.worker_limits import DEFAULT_WORKER_MEMORY_MIB as DEFAULT_WORKER_MEMORY_MIB
from rowside.domain.worker_limits import DEFAULT_WORKER_SCRATCH_MIB as DEFAULT_WORKER_SCRATCH_MIB
from rowside.domain.worker_limits import MIB as MIB
from rowside.domain.worker_limits import WorkerLimits as WorkerLimits
from rowside.domain.worker_limits import worker_limits_from_env as worker_limits_from_env

DEFAULT_PENDING_EXPORT_MIB = 64
type ExportFormat = Literal["csv", "parquet", "xlsx"]


@dataclass(frozen=True)
class ExportFileSpec:
    """Define the extension and media type for an export format."""

    extension: str
    media_type: str


EXPORT_FILE_SPECS: dict[ExportFormat, ExportFileSpec] = {
    "csv": ExportFileSpec(extension="csv", media_type="text/csv; charset=utf-8"),
    "parquet": ExportFileSpec(extension="parquet", media_type="application/vnd.apache.parquet"),
    "xlsx": ExportFileSpec(
        extension="xlsx", media_type="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet"
    ),
}
