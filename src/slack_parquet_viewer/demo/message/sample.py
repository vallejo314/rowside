"""Build example file information and rows without reading a Slack upload."""

from slack_parquet_viewer.domain.file_info import FileInfo
from slack_parquet_viewer.domain.query_result import QueryResult
from slack_parquet_viewer.domain.schema import Column


def example_inspection() -> tuple[FileInfo, QueryResult]:
    """Provide a repeatable example for rendering and interaction checks.

    Returns:
        Example file information and a bounded result with matching columns.
    """
    columns = (
        Column(name="id", data_type="BIGINT"),
        Column(name="status", data_type="VARCHAR"),
        Column(name="amount", data_type="DECIMAL(10,2)"),
        Column(name="created_at", data_type="TIMESTAMP"),
        Column(name="note", data_type="VARCHAR"),
    )
    file_info = FileInfo(
        filename="orders.parquet",
        size_bytes=12_345,
        row_count=3,
        columns=columns,
    )
    query_result = QueryResult(
        columns=columns,
        rows=(
            (1, "active", "12.50", "2026-09-29 12:30:00", "Short note"),
            (
                2,
                "pending",
                "30.00",
                "2026-09-29 13:45:00",
                "Customer requested a corrected invoice after changing the shipping address. "
                "The order is on hold until billing confirms the replacement document.",
            ),
            (3, None, "0.00", "2026-09-29 14:00:00", ""),
        ),
    )
    return file_info, query_result
