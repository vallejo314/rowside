"""Standalone smoke-test CLI for the isolated local PostgreSQL worker.

Runs a fixed 5-row query against the `demo-analytics` resource in
`.tools/db-resources.local.json` and closes the container session when done.
"""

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
    """Run a 5-row smoke query against `demo-analytics` and print the rows and snapshot ID.

    Loads `.tools/db-resources.local.json`, requires `demo-analytics` with
    `transport="isolated_local"`, starts a short-lived
    `DatabaseContainerSession`, and closes it in `finally`. Raises `ValueError`
    if the resource registry or its secret file is missing or invalid,
    `TimeoutError` on startup or query timeout, or `RuntimeError` if
    `demo-analytics` is unconfigured or the worker returns an error.
    """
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
