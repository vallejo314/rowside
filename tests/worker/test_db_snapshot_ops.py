"""Keep CSV export independent of file-backed snapshot export paths."""

import pytest

from rowside.data.db_snapshot import DatabaseSnapshotStore
from rowside.domain.export import ExportFormat
from rowside.domain.query_session import SnapshotExportRequest, SnapshotExportResult
from rowside.domain.schema import Column
from rowside.worker.db_protocol import DatabaseWorkerRequest
from rowside.worker.db_snapshot_ops import execute_database_snapshot_operation


@pytest.mark.parametrize("format", ["csv", "parquet", "xlsx"])
def test_export_directory_is_required_only_for_file_formats(format: ExportFormat) -> None:
    store = DatabaseSnapshotStore()
    result_id = "a" * 32
    try:
        store.publish(
            owner="owner",
            viewer_key="viewer",
            resource_id="warehouse",
            result_id=result_id,
            columns=(Column(name="value", data_type="INTEGER"),),
            table_name="result",
            order_column="row_order",
            connection=store.new_connection(result_id),
            size_bytes=1,
        )
        with store.acquire("owner", "warehouse", result_id) as (_snapshot, connection):
            connection.execute("CREATE TABLE result AS SELECT 0::BIGINT AS row_order, 7::INTEGER AS value")
        request = DatabaseWorkerRequest(
            request_id="b" * 32,
            owner="owner",
            viewer_key="viewer",
            operation="export",
            export=SnapshotExportRequest(result_id=result_id),
            format=format,
        )
        if format == "csv":
            result = execute_database_snapshot_operation(
                request, store=store, resource_id="warehouse", max_export_bytes=4096
            )
            assert isinstance(result, SnapshotExportResult)
            assert result.content == b'"value"\r\n"7"\r\n'
        else:
            with pytest.raises(ValueError, match="Export directory is not configured"):
                execute_database_snapshot_operation(
                    request, store=store, resource_id="warehouse", max_export_bytes=4096
                )
    finally:
        store.close()
