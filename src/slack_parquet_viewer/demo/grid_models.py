"""Request fields specific to the fixed orders grid demo."""

from typing import Literal

from slack_parquet_viewer.domain.row_block import RowRange

type ExampleSortColumn = Literal["id", "status", "amount", "created_at", "note"]


class ExampleRowRange(RowRange):
    """Limit the fixed orders demo to columns its SQL query can sort."""

    sort_by: ExampleSortColumn | None = None
