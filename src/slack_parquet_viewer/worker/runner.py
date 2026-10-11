"""Launch and supervise a child process for one row query."""

import math
import os
import subprocess
import sys
from pathlib import Path

from pydantic import ValidationError

from slack_parquet_viewer.domain.row_block import RowBlock
from slack_parquet_viewer.domain.row_request import RowRequest
from slack_parquet_viewer.worker.protocol import RowWorkerJob

DEFAULT_TIMEOUT_SECONDS = 5.0
MAX_TIMEOUT_SECONDS = 600.0
_WORKER_MODULE = "slack_parquet_viewer.worker.main"
_ALLOWED_ENV_KEYS = frozenset({"PATH", "SYSTEMROOT", "WINDIR", "TEMP", "TMP", "TMPDIR"})


class WorkerTimeoutError(TimeoutError):
    """Signal that the child process exceeded its deadline."""


class WorkerProcessError(RuntimeError):
    """Signal that the worker failed or returned an invalid response."""


def fetch_rows_in_worker(
    request: RowRequest,
    path: Path,
    *,
    tie_break_column: str,
    timeout_seconds: float = DEFAULT_TIMEOUT_SECONDS,
) -> RowBlock:
    """Run one fixed-shape Parquet row query in a child process.

    Args:
        request: Validated range, sorts, and filters for one row block.
        path: Caller-trusted path to a local Parquet file.
        tie_break_column: Caller-supplied column known to be unique.
        timeout_seconds: Positive finite wall-clock limit, capped at ten minutes.

    Returns:
        The row block returned by the child, validated against its model.

    Raises:
        ValueError: If the deadline is not finite or outside the allowed range.
        WorkerTimeoutError: If the child exceeds the deadline.
        WorkerProcessError: If the child fails or returns an invalid response.
    """
    if not math.isfinite(timeout_seconds) or not 0 < timeout_seconds <= MAX_TIMEOUT_SECONDS:
        raise ValueError(f"Worker timeout must be greater than zero and at most {MAX_TIMEOUT_SECONDS:g} seconds")
    job = RowWorkerJob(path=path.resolve(), request=request, tie_break_column=tie_break_column)
    try:
        completed = subprocess.run(
            [sys.executable, "-I", "-B", "-m", _WORKER_MODULE],
            input=job.model_dump_json(),
            text=True,
            encoding="utf-8",
            capture_output=True,
            check=False,
            timeout=timeout_seconds,
            env=_worker_environment(),
            cwd=job.path.parent,
        )
    except subprocess.TimeoutExpired as error:
        raise WorkerTimeoutError("Row worker exceeded its deadline") from error
    if completed.returncode != 0:
        raise WorkerProcessError(f"Row worker exited with status {completed.returncode}")
    try:
        return RowBlock.model_validate_json(completed.stdout)
    except ValidationError as error:
        raise WorkerProcessError("Row worker returned an invalid block") from error


def _worker_environment() -> dict[str, str]:
    """Keep only required environment keys, excluding Slack credentials and Python overrides."""
    return {key: value for key, value in os.environ.items() if key.upper() in _ALLOWED_ENV_KEYS}
