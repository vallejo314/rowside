"""Query a real Parquet file through the private HTTP supervisor boundary."""

import asyncio
from pathlib import Path

import httpx2

from slack_parquet_viewer.demo.fixture import write_example_csv, write_example_parquet
from slack_parquet_viewer.domain.query_request import QueryRowRequest
from slack_parquet_viewer.domain.source_reader import CsvReader, ParquetReader
from slack_parquet_viewer.worker.supervisor import WorkerSupervisor
from slack_parquet_viewer.worker.supervisor_api import create_supervisor_app
from slack_parquet_viewer.worker.supervisor_client import SupervisorHttpClient


def test_private_supervisor_queries_a_file_in_an_isolated_container(tmp_path: Path) -> None:
    key = "a" * 32
    source = write_example_parquet(tmp_path / key / "source")
    supervisor = WorkerSupervisor(tmp_path)
    app = create_supervisor_app(supervisor, api_token="s" * 32)
    client = SupervisorHttpClient("http://127.0.0.1:9009", api_token="s" * 32, transport=httpx2.ASGITransport(app=app))

    async def exercise() -> None:
        try:
            session_id = await client.open(key, ParquetReader())
            schema = await client.fetch_schema(session_id)
            assert [column.name for column in schema.columns] == ["id", "status", "amount", "created_at", "note"]
            result = await client.run_query(
                session_id,
                QueryRowRequest(sql="SELECT count(*) AS total FROM data", start_row=0, end_row=1),
            )
            assert result.block.rows == ((400,),)
            await client.close(session_id)
        finally:
            await supervisor.close_all()
            await client.aclose()

    asyncio.run(exercise())
    assert not source.parent.exists()


def test_private_supervisor_opens_csv_with_an_explicit_reader(tmp_path: Path) -> None:
    key = "b" * 32
    source = write_example_csv(tmp_path / key / "source")
    supervisor = WorkerSupervisor(tmp_path)
    app = create_supervisor_app(supervisor, api_token="s" * 32)
    client = SupervisorHttpClient("http://127.0.0.1:9009", api_token="s" * 32, transport=httpx2.ASGITransport(app=app))

    async def exercise() -> None:
        try:
            session_id = await client.open(key, CsvReader())
            schema = await client.fetch_schema(session_id)
            assert [column.name for column in schema.columns] == ["id", "status", "amount", "created_at", "note"]
            result = await client.run_query(
                session_id,
                QueryRowRequest(sql="SELECT count(*) AS total FROM data", start_row=0, end_row=1),
            )
            assert result.block.rows == ((400,),)
            await client.close(session_id)
        finally:
            await supervisor.close_all()
            await client.aclose()

    asyncio.run(exercise())
    assert not source.parent.exists()
