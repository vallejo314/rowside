"""Limits shared by PostgreSQL and StarRocks result snapshots."""

MAX_ROWS = 10_000
MAX_COLUMNS = 128
MAX_RESULT_BYTES = 16 * 1024 * 1024
MAX_CELL_BYTES = 256 * 1024
MAX_ROW_BYTES = 2 * 1024 * 1024
TOTAL_SECONDS = 25

CELL_LIMIT_MESSAGE = "Result contains a cell over 256 KiB"
ROW_LIMIT_MESSAGE = "Result contains a row over 2 MiB"
RESULT_LIMIT_MESSAGE = "Result exceeds 16 MiB; narrow the query"


def row_limit_message(max_rows: int = MAX_ROWS) -> str:
    """Use the same row-limit guidance for both database engines."""
    return f"Query returns more than {max_rows:,} rows. Add WHERE or LIMIT to run and export a smaller result."
