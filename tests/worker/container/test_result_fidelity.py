"""Keep exact result values and earlier snapshots in the isolated worker."""

import asyncio
import csv
import io
import os
from pathlib import Path

import duckdb

from slack_parquet_viewer.domain.query_request import QueryRowRequest
from slack_parquet_viewer.domain.query_session import SnapshotExportRequest, SnapshotRowRequest
from slack_parquet_viewer.domain.source_reader import ParquetReader
from slack_parquet_viewer.worker.container.runner import ContainerWorkerSession
from slack_parquet_viewer.worker.container.runtime import DEFAULT_WORKER_IMAGE


def test_nested_and_precise_values_preserve_the_worker_and_previous_result(tmp_path: Path) -> None:
    path = tmp_path / "source.parquet"
    with duckdb.connect() as connection:
        connection.sql("SELECT 1 AS id").write_parquet(str(path))

    async def exercise() -> None:
        async with ContainerWorkerSession(
            path, reader=ParquetReader(), image=os.environ.get("SPV_CONTAINER_TEST_IMAGE", DEFAULT_WORKER_IMAGE)
        ) as session:
            first = await session.run_query(QueryRowRequest(sql="SELECT * FROM data", start_row=0, end_row=1))
            result = await session.run_query(
                QueryRowRequest(
                    sql="SELECT [1.25::DECIMAL(10,2), NULL] AS items, "
                    "[TIME_NS '12:34:56.123456789'] AS clocks, "
                    "TIMESTAMP_NS '2026-10-17 12:34:56.123456789' AS stamp, "
                    "0.1234567890123456789012345678::DECIMAL(38,28) AS precise, "
                    "INTERVAL '1 month' AS duration",
                    start_row=0,
                    end_row=1,
                )
            )
            expected = (
                "[1.25, NULL]",
                "['12:34:56.123456789']",
                "2026-10-17 12:34:56.123456789",
                "0.1234567890123456789012345678",
                "1 month",
            )
            assert result.block.rows == (expected,)
            exported = await session.fetch_query_export("csv", SnapshotExportRequest(result_id=result.result_id))
            assert list(csv.reader(io.StringIO(exported.content.decode())))[1] == list(expected)
            page = await session.fetch_query_json(
                SnapshotRowRequest(result_id=result.result_id, start_row=0, end_row=1)
            )
            assert '"precise": 0.1234567890123456789012345678' in page.records[0]
            assert (
                await session.fetch_query_rows(SnapshotRowRequest(result_id=first.result_id, start_row=0, end_row=1))
            ).rows == ((1,),)
            assert session.is_running

    asyncio.run(exercise())
