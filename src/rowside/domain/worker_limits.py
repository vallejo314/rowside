"""Validate server-owned resource budgets shared by the API and worker."""

from collections.abc import Mapping
from typing import Self

from pydantic import BaseModel, ConfigDict, Field, model_validator

from rowside.settings import reject_legacy_settings

MIB = 1024 * 1024
DEFAULT_MAX_EXPORT_MIB = 32
DEFAULT_WORKER_MEMORY_MIB = 1332  # Nearest whole MiB above 1.3 GiB.
DEFAULT_WORKER_SCRATCH_MIB = 256
DEFAULT_DUCKDB_MEMORY_MIB = 512
DEFAULT_EXPORT_TIMEOUT_SECONDS = 60
_EXPORT_MEMORY_MULTIPLIER = 8  # Allow for file bytes, base64, JSON, and response buffers.
_MIN_EXPORT_MEMORY_MIB = 256  # Bounded Excel workbooks need room even when the ZIP cap is small.
_ENVIRONMENT_FIELDS = {
    "max_export_mib": ("ROWSIDE_MAX_EXPORT_MIB", DEFAULT_MAX_EXPORT_MIB),
    "memory_mib": ("ROWSIDE_WORKER_MEMORY_MIB", DEFAULT_WORKER_MEMORY_MIB),
    "scratch_mib": ("ROWSIDE_WORKER_SCRATCH_MIB", DEFAULT_WORKER_SCRATCH_MIB),
    "duckdb_memory_mib": ("ROWSIDE_DUCKDB_MEMORY_MIB", DEFAULT_DUCKDB_MEMORY_MIB),
    "export_timeout_seconds": ("ROWSIDE_EXPORT_TIMEOUT_SECONDS", DEFAULT_EXPORT_TIMEOUT_SECONDS),
}
WORKER_LIMIT_ENV_KEYS = tuple(name for name, _default in _ENVIRONMENT_FIELDS.values())


class WorkerLimits(BaseModel):
    """Match export size and timeout to a worker's Docker resources."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    max_export_mib: int = Field(default=DEFAULT_MAX_EXPORT_MIB, ge=1)
    memory_mib: int = Field(default=DEFAULT_WORKER_MEMORY_MIB, ge=512)
    scratch_mib: int = Field(default=DEFAULT_WORKER_SCRATCH_MIB, ge=32)
    duckdb_memory_mib: int = Field(default=DEFAULT_DUCKDB_MEMORY_MIB, ge=128)
    export_timeout_seconds: int = Field(default=DEFAULT_EXPORT_TIMEOUT_SECONDS, ge=1, le=600)

    @model_validator(mode="after")
    def reserve_export_memory(self) -> Self:
        """Reserve memory for DuckDB, bounded Excel writing, and export transport."""
        export_memory = max(_EXPORT_MEMORY_MULTIPLIER * self.max_export_mib, _MIN_EXPORT_MEMORY_MIB)
        reserved = self.scratch_mib + export_memory + 128
        if self.memory_mib < reserved + self.duckdb_memory_mib:
            raise ValueError("Worker memory is too small for the configured export and scratch limits")
        return self

    @property
    def max_export_bytes(self) -> int:
        """Return the configured cap in bytes for file and ticket checks."""
        return self.max_export_mib * MIB

    @property
    def max_response_bytes(self) -> int:
        """Return the response limit for a base64 export and JSON envelope."""
        encoded_size = 4 * ((self.max_export_bytes + 2) // 3)
        return max(24 * MIB, encoded_size + MIB)

    @property
    def duckdb_memory_limit(self) -> str:
        """Return DuckDB's separately configured memory limit."""
        return f"{self.duckdb_memory_mib}MiB"

    @property
    def duckdb_temp_limit(self) -> str:
        """Return the portion of scratch space available for DuckDB spill files."""
        return f"{self.scratch_mib * 3 // 4}MiB"


def worker_limits_from_env(environ: Mapping[str, str]) -> WorkerLimits:
    """Read server-owned worker and export settings at startup."""
    reject_legacy_settings(environ)
    return WorkerLimits.model_validate(
        {field: environ.get(name, default) for field, (name, default) in _ENVIRONMENT_FIELDS.items()}
    )
