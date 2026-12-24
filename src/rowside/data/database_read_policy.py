"""Shared row, column, byte, and deadline caps for database result snapshots.

Defines the limits (`MAX_ROWS`, `MAX_COLUMNS`, `MAX_RESULT_BYTES`,
`MAX_CELL_BYTES`, `MAX_ROW_BYTES`, `TOTAL_SECONDS`) and user-facing messages
used by both the PostgreSQL and StarRocks snapshot readers.
"""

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
    """Format the user-facing error message when a database query exceeds `max_rows`."""
    return f"Query returns more than {max_rows:,} rows. Add WHERE or LIMIT to run and export a smaller result."
