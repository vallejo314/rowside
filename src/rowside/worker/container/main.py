"""In-container CLI entrypoint and fixed mount paths for the file-worker image.

Defines `main` along with `CONTAINER_SOURCE`, `CONTAINER_SCRATCH`, and
`CONTAINER_EXPORT`. Checks that the parent's `WorkerStart` message matches the
container's fixed `/input/source`, `/scratch`, and `/export` mounts before
handing off to `serve`.
"""

import sys
from pathlib import Path

from rowside.worker.container.runtime import (
    CONTAINER_EXPORT_PATH,
    CONTAINER_SCRATCH_PATH,
    CONTAINER_SOURCE_PATH,
)
from rowside.worker.container.serve import serve
from rowside.worker.protocol import WorkerStart

CONTAINER_SOURCE = Path(CONTAINER_SOURCE_PATH)
CONTAINER_SCRATCH = Path(CONTAINER_SCRATCH_PATH)
CONTAINER_EXPORT = Path(CONTAINER_EXPORT_PATH)


def main() -> None:
    """Read one `WorkerStart` JSON line from `stdin`, verify fixed mounts, and run `serve`.

    Raises:
        ValidationError: If the startup JSON line is malformed.
        ValueError: If `WorkerStart` specifies paths other than
            `CONTAINER_SOURCE`, `CONTAINER_SCRATCH`, and `CONTAINER_EXPORT`.
        FileNotFoundError: If `/input/source` is not a file or `/scratch` /
            `/export` are not directories.
    """
    start = WorkerStart.model_validate_json(sys.stdin.buffer.readline())
    if (
        start.source.path != CONTAINER_SOURCE
        or start.scratch_directory != CONTAINER_SCRATCH
        or start.export_directory != CONTAINER_EXPORT
    ):
        raise ValueError("Container worker paths must match its source, scratch, and export mounts")
    if not CONTAINER_SOURCE.is_file() or not CONTAINER_SCRATCH.is_dir() or not CONTAINER_EXPORT.is_dir():
        raise FileNotFoundError("Container worker source, scratch, or export mount is missing")
    serve(start)


if __name__ == "__main__":
    main()
