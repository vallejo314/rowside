"""Run the row protocol against fixed mounts inside a worker container."""

import sys
from pathlib import Path

from slack_parquet_viewer.worker.container.runtime import (
    CONTAINER_EXPORT_PATH,
    CONTAINER_SCRATCH_PATH,
    CONTAINER_SOURCE_PATH,
)
from slack_parquet_viewer.worker.container.serve import serve
from slack_parquet_viewer.worker.protocol import WorkerStart

CONTAINER_SOURCE = Path(CONTAINER_SOURCE_PATH)
CONTAINER_SCRATCH = Path(CONTAINER_SCRATCH_PATH)
CONTAINER_EXPORT = Path(CONTAINER_EXPORT_PATH)


def main() -> None:
    """Serve requests only for the container's fixed source and scratch mounts.

    Raises:
        ValueError: If the parent assigns different in-container paths.
        FileNotFoundError: If either expected mount is missing.
    """
    start = WorkerStart.model_validate_json(sys.stdin.buffer.readline())
    if (
        start.source.path != CONTAINER_SOURCE
        or start.scratch_directory != CONTAINER_SCRATCH
        or start.export_directory != CONTAINER_EXPORT
    ):
        raise ValueError("Container worker paths must match its source and scratch mounts")
    if not CONTAINER_SOURCE.is_file() or not CONTAINER_SCRATCH.is_dir() or not CONTAINER_EXPORT.is_dir():
        raise FileNotFoundError("Container worker source or scratch mount is missing")
    serve(start)


if __name__ == "__main__":
    main()
