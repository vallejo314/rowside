"""Query supported files through the private HTTP supervisor boundary."""

import asyncio
from collections.abc import Callable
from pathlib import Path

import httpx2
import pytest

from rowside.demo.fixtures.orders import write_example_csv, write_example_json, write_example_parquet
from rowside.domain.query_request import QueryRowRequest
from rowside.domain.query_session import SnapshotRowRequest
from rowside.domain.source_reader import CsvReader, FileReader, JsonReader, ParquetReader
from rowside.worker.supervisor.api import create_supervisor_app
from rowside.worker.supervisor.client import SupervisorHttpClient
from rowside.worker.supervisor.manager import WorkerSupervisor


@pytest.mark.parametrize(
    ("write_fixture", "reader"),
    [
        (write_example_parquet, ParquetReader()),
        (write_example_csv, CsvReader()),
        (write_example_json, JsonReader()),
    ],
)
def test_private_supervisor_queries_a_file_in_an_isolated_container(
    tmp_path: Path, write_fixture: Callable[[Path], Path], reader: FileReader
) -> None:
    key = "a" * 32
    source = write_fixture(tmp_path / key / "source")
    supervisor = WorkerSupervisor(tmp_path)
    app = create_supervisor_app(supervisor, api_token="s" * 32)
    client = SupervisorHttpClient("http://127.0.0.1:9009", api_token="s" * 32, transport=httpx2.ASGITransport(app=app))

    async def exercise() -> None:
        try:
            session_id = await client.open(key, reader)
            schema = await client.fetch_schema(session_id)
            assert [column.name for column in schema.columns] == [
                "id",
                "status",
                "amount",
                "created_at",
                "note",
                "customer_id",
                "customer_name",
                "region",
                "sales_channel",
                "quantity",
                "shipping_cost",
                "priority",
            ]
            count = await client.run_query(
                session_id,
                QueryRowRequest(sql="SELECT count(*) AS total FROM data", start_row=0, end_row=1),
            )
            assert count.block.rows == ((400,),)
            rows = await client.run_query(
                session_id,
                QueryRowRequest(sql="SELECT id FROM data ORDER BY id", start_row=0, end_row=1),
            )
            assert rows.block.rows == ((1,),)
            next_page = await client.fetch_query_rows(
                session_id, SnapshotRowRequest(result_id=rows.result_id, start_row=1, end_row=2)
            )
            assert next_page.rows == ((2,),)
            json_page = await client.fetch_query_json(
                session_id, SnapshotRowRequest(result_id=rows.result_id, start_row=1, end_row=2)
            )
            assert json_page.records == ('{\n    "id": 2\n}',)
            await client.close(session_id)
        finally:
            await supervisor.close_all()
            await client.aclose()

    asyncio.run(exercise())
    assert not source.parent.exists()
