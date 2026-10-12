"""Run the row protocol against fixed mounts inside a worker container."""

import sys
from pathlib import Path

from slack_parquet_viewer.worker.protocol import RowWorkerStart
from slack_parquet_viewer.worker.serve import serve

CONTAINER_SOURCE = Path("/input/source.parquet")
CONTAINER_SCRATCH = Path("/scratch")


def main() -> None:
    """Serve requests only for the container's fixed source and scratch mounts.

    Raises:
        ValueError: If the parent assigns different in-container paths.
        FileNotFoundError: If either expected mount is missing.
    """
    start = RowWorkerStart.model_validate_json(sys.stdin.buffer.readline())
    if start.source.path != CONTAINER_SOURCE or start.scratch_directory != CONTAINER_SCRATCH:
        raise ValueError("Container worker paths must match its source and scratch mounts")
    if not CONTAINER_SOURCE.is_file() or not CONTAINER_SCRATCH.is_dir():
        raise FileNotFoundError("Container worker source or scratch mount is missing")
    serve(start)


if __name__ == "__main__":
    main()
