"""Run a fixed synthetic read through the isolated PostgreSQL worker."""

import asyncio
from pathlib import Path
from uuid import uuid4

from rowside.domain.db_resource import load_database_resources
from rowside.domain.query_session import QueryRunResult
from rowside.domain.row_request import RowRequest
from rowside.worker.db_container import DatabaseContainerSession
from rowside.worker.db_protocol import DatabaseWorkerRequest

ROOT = Path(__file__).resolve().parents[1]
REGISTRY = Path(".tools/db-resources.local.json")


def main() -> None:
    """Print five seeded orders without opening a persistent hosted service."""
    asyncio.run(_run())


async def _run() -> None:
    registry = load_database_resources(ROOT, REGISTRY)
    resource = next((item for item in registry.resources if item.id == "demo-analytics"), None)
    if resource is None or resource.transport != "isolated_local":
        raise RuntimeError("Configure the local Demo Analytics resource before running this smoke test")
    session = DatabaseContainerSession(resource, root=ROOT)
    await session.start()
    try:
        response = await session.request(
            DatabaseWorkerRequest(
                request_id=uuid4().hex,
                owner="local-demo",
                viewer_key="local-demo",
                operation="run",
                sql="SELECT order_id, amount_usd, status FROM demo.orders ORDER BY order_id LIMIT 5",
                rows=RowRequest(start_row=0, end_row=5),
            )
        )
        if response.error is not None:
            raise RuntimeError(f"Demo read failed: {response.error}")
        result = QueryRunResult.model_validate(response.result)
        print(" | ".join(column.name for column in result.block.columns))
        for row in result.block.rows:
            print(" | ".join(str(value) for value in row))
        print(f"Snapshot: {result.result_id}")
    finally:
        await session.close()


if __name__ == "__main__":
    main()
