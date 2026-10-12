"""Start a native Parquet worker with its platform sandbox."""

import sys

from slack_parquet_viewer.worker.protocol import RowWorkerStart
from slack_parquet_viewer.worker.serve import serve

if sys.platform == "linux":
    from slack_parquet_viewer.worker.linux_filesystem import restrict_linux_filesystem
    from slack_parquet_viewer.worker.linux_limits import apply_linux_worker_limits
    from slack_parquet_viewer.worker.linux_network import isolate_linux_network


def main() -> None:
    """Apply native isolation, then serve one assigned Parquet source."""
    if sys.platform == "linux":
        apply_linux_worker_limits()
        isolate_linux_network()
    start = RowWorkerStart.model_validate_json(sys.stdin.buffer.readline())
    if sys.platform == "linux":
        restrict_linux_filesystem(start.source.path, start.scratch_directory)
    serve(start)


if __name__ == "__main__":
    main()
