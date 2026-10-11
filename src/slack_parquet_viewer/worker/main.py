"""Execute one fixed-shape row query in a child process."""

import sys

from slack_parquet_viewer.data.parquet_query import fetch_parquet_rows
from slack_parquet_viewer.worker.protocol import RowWorkerJob


def main() -> None:
    """Read one job from stdin and write the resulting row block to stdout."""
    job = RowWorkerJob.model_validate_json(sys.stdin.read())
    block = fetch_parquet_rows(job.request, job.path, tie_break_column=job.tie_break_column)
    sys.stdout.write(block.model_dump_json())


if __name__ == "__main__":
    main()
