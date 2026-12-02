"""Verify database routes recheck grants and bind results to viewer sessions."""

import asyncio

import httpx2
from fastapi import FastAPI

from rowside.auth.viewer_sessions import ViewerSessions
from rowside.domain.db_query import DatabaseCatalog
from rowside.domain.db_resource import DatabaseResourceRegistry
from rowside.domain.query_session import QueryRunResult, SnapshotExportResult
from rowside.domain.row_block import RowBlock
from rowside.domain.schema import Column
from rowside.domain.viewer_scope import DatabaseViewerScope
from rowside.hosted.db_query_api import create_database_query_router
from rowside.worker.db_protocol import DatabaseWorkerRequest, DatabaseWorkerResponse
from tests.factories.db_resource import DatabaseResourceFactory, StarRocksResourceFactory

_RESULT_ID = "a" * 32


class _Client:
    def __init__(self) -> None:
        self.owner: str | None = None
        self.requests: list[DatabaseWorkerRequest] = []

    async def execute(self, resource_id: str, request: DatabaseWorkerRequest) -> DatabaseWorkerResponse:
        assert resource_id == "demo-analytics"
        self.requests.append(request)
        if request.operation == "run":
            self.owner = request.owner
            block = RowBlock(
                columns=(Column(name="value", data_type="INTEGER"),),
                rows=((1,),),
                start_row=0,
                end_of_result=True,
            )
            return DatabaseWorkerResponse(
                request_id=request.request_id,
                result=QueryRunResult(result_id=_RESULT_ID, block=block).model_dump(mode="json"),
            )
        if request.owner != self.owner:
            return DatabaseWorkerResponse(request_id=request.request_id, error="expired_result")
        return DatabaseWorkerResponse(
            request_id=request.request_id,
            result=RowBlock(
                columns=(Column(name="value", data_type="INTEGER"),),
                rows=((1,),),
                start_row=0,
                end_of_result=True,
            ).model_dump(mode="json"),
        )

    async def aclose(self) -> None:
        pass


class _MalformedClient:
    async def execute(self, _resource_id: str, request: DatabaseWorkerRequest) -> DatabaseWorkerResponse:
        return DatabaseWorkerResponse(request_id=request.request_id, result={"columns": "not columns"})

    async def aclose(self) -> None:
        pass


class _CatalogClient:
    async def execute(self, _resource_id: str, request: DatabaseWorkerRequest) -> DatabaseWorkerResponse:
        assert request.operation == "metadata"
        return DatabaseWorkerResponse(
            request_id=request.request_id,
            result=DatabaseCatalog(database_name="rowside_demo", columns=()).model_dump(mode="json"),
        )

    async def aclose(self) -> None:
        pass


class _StarRocksClient:
    def __init__(self) -> None:
        self.requests: list[str] = []

    async def execute(self, resource_id: str, request: DatabaseWorkerRequest) -> DatabaseWorkerResponse:
        self.requests.append(resource_id)
        return DatabaseWorkerResponse(
            request_id=request.request_id,
            result=DatabaseCatalog(database_name="rowside_demo", columns=()).model_dump(mode="json"),
        )

    async def aclose(self) -> None:
        pass


class _TwoResourceClient:
    async def execute(self, resource_id: str, request: DatabaseWorkerRequest) -> DatabaseWorkerResponse:
        result_id = "a" * 32 if resource_id == "demo-analytics" else "b" * 32
        if request.operation == "run":
            block = RowBlock(
                columns=(Column(name="value", data_type="INTEGER"),),
                rows=((1,),),
                start_row=0,
                end_of_result=True,
            )
            result = QueryRunResult(result_id=result_id, block=block).model_dump(mode="json")
        elif request.operation == "export":
            assert request.export is not None
            assert request.export.result_id == result_id
            result = SnapshotExportResult.from_bytes(f"source\n{resource_id}\n".encode()).model_dump(mode="json")
        else:
            raise AssertionError(f"Unexpected operation: {request.operation}")
        return DatabaseWorkerResponse(request_id=request.request_id, result=result)

    async def aclose(self) -> None:
        pass


class _OverlappingClient(_TwoResourceClient):
    def __init__(self) -> None:
        self.running = asyncio.Event()
        self.finish = asyncio.Event()

    async def execute(self, resource_id: str, request: DatabaseWorkerRequest) -> DatabaseWorkerResponse:
        if request.operation == "run" and request.sql == "SELECT 1":
            self.running.set()
            await self.finish.wait()
            return await super().execute("different-id", request)
        return await super().execute(resource_id, request)


def test_database_routes_bind_resource_and_result_owner() -> None:
    asyncio.run(_check_database_routes())


def test_database_routes_dispatch_starrocks_only_for_granted_users() -> None:
    asyncio.run(_check_starrocks_dispatch())


def test_export_remains_available_after_running_on_another_resource() -> None:
    asyncio.run(_check_cross_resource_export())


def test_late_query_cannot_revoke_newer_query_exports() -> None:
    asyncio.run(_check_overlapping_queries())


async def _check_overlapping_queries() -> None:
    sessions = ViewerSessions(b"k" * 32)
    resource = DatabaseResourceFactory.build(id="demo-analytics", allowed_user_ids=frozenset({"U123"}))
    worker = _OverlappingClient()
    app = FastAPI()
    app.include_router(create_database_query_router(sessions, DatabaseResourceRegistry(resources=(resource,)), worker))
    bearer = sessions.exchange(sessions.issue_launch(DatabaseViewerScope(team_id="T123", user_id="U123"))).token
    headers = {"Authorization": f"Bearer {bearer}"}
    async with httpx2.AsyncClient(transport=httpx2.ASGITransport(app=app), base_url="http://test") as http:
        body = {"resource_id": resource.id, "start_row": 0, "end_row": 1}
        async with asyncio.TaskGroup() as group:
            older = group.create_task(
                http.post("/database/query/run", headers=headers, json={**body, "sql": "SELECT 1"})
            )
            try:
                await asyncio.wait_for(worker.running.wait(), timeout=2)
                newer = await http.post("/database/query/run", headers=headers, json={**body, "sql": "SELECT 2"})
                assert newer.status_code == 200
                export_body = {"resource_id": resource.id, "result_id": newer.json()["result_id"]}
                export = await http.post("/database/query/export/csv", headers=headers, json=export_body)
                assert export.status_code == 200
            finally:
                worker.finish.set()
        assert older.result().status_code == 409
        download = await http.get(export.json()["download_path"])
        assert download.status_code == 200
        assert (await http.post("/database/query/export/csv", headers=headers, json=export_body)).status_code == 200


async def _check_starrocks_dispatch() -> None:
    sessions = ViewerSessions(b"k" * 32)
    resource = StarRocksResourceFactory.build(
        id="warehouse",
        label="Warehouse",
        allowed_user_ids=frozenset({"U123"}),
    )
    client = _StarRocksClient()
    app = FastAPI()
    app.include_router(create_database_query_router(sessions, DatabaseResourceRegistry(resources=(resource,)), client))
    allowed = sessions.exchange(sessions.issue_launch(DatabaseViewerScope(team_id="T123", user_id="U123"))).token
    denied = sessions.exchange(sessions.issue_launch(DatabaseViewerScope(team_id="T123", user_id="U999"))).token
    async with httpx2.AsyncClient(transport=httpx2.ASGITransport(app=app), base_url="http://test") as http:
        allowed_catalog = await http.get("/database/warehouse/catalog", headers={"Authorization": f"Bearer {allowed}"})
        denied_catalog = await http.get("/database/warehouse/catalog", headers={"Authorization": f"Bearer {denied}"})
        assert allowed_catalog.status_code == 200
        assert denied_catalog.status_code == 404
        assert denied_catalog.json() == {"detail": "Database resource is unavailable"}
    assert client.requests == ["warehouse"]


async def _check_database_routes() -> None:
    sessions = ViewerSessions(b"k" * 32)
    resource = DatabaseResourceFactory.build(
        id="demo-analytics",
        label="Demo Analytics",
        allowed_user_ids=frozenset({"U123"}),
        username="rowside_reader",
    )
    client = _Client()
    registry = DatabaseResourceRegistry(resources=(resource,))
    app = FastAPI()
    app.include_router(create_database_query_router(sessions, registry, client))
    first = sessions.exchange(sessions.issue_launch(DatabaseViewerScope(team_id="T123", user_id="U123"))).token
    second = sessions.exchange(sessions.issue_launch(DatabaseViewerScope(team_id="T123", user_id="U123"))).token
    denied = sessions.exchange(sessions.issue_launch(DatabaseViewerScope(team_id="T123", user_id="U999"))).token
    async with httpx2.AsyncClient(transport=httpx2.ASGITransport(app=app), base_url="http://test") as http:
        run = await http.post(
            "/database/query/run",
            headers={"Authorization": f"Bearer {first}"},
            json={"resource_id": resource.id, "sql": "SELECT 1", "start_row": 0, "end_row": 10},
        )
        assert run.status_code == 200
        assert run.json()["result_id"] == _RESULT_ID
        page = {"resource_id": resource.id, "result_id": _RESULT_ID, "start_row": 0, "end_row": 10}
        own = await http.post("/database/query/rows", headers={"Authorization": f"Bearer {first}"}, json=page)
        other = await http.post("/database/query/rows", headers={"Authorization": f"Bearer {second}"}, json=page)
        denied_call = await http.post("/database/query/rows", headers={"Authorization": f"Bearer {denied}"}, json=page)
        assert own.status_code == 200
        assert other.status_code == 410
        assert denied_call.status_code == 404
        assert len(client.requests) == 3
        assert client.requests[0].viewer_key == "T123:U123"
        assert client.requests[0].owner != client.requests[2].owner
    malformed_app = FastAPI()
    malformed_app.include_router(create_database_query_router(sessions, registry, _MalformedClient()))
    async with httpx2.AsyncClient(transport=httpx2.ASGITransport(app=malformed_app), base_url="http://test") as http:
        malformed = await http.get("/database/demo-analytics/catalog", headers={"Authorization": f"Bearer {first}"})
        assert malformed.status_code == 502
        assert malformed.json()["detail"]["code"] == "internal"
    catalog_app = FastAPI()
    catalog_app.include_router(create_database_query_router(sessions, registry, _CatalogClient()))
    async with httpx2.AsyncClient(transport=httpx2.ASGITransport(app=catalog_app), base_url="http://test") as http:
        catalog = await http.get("/database/demo-analytics/catalog", headers={"Authorization": f"Bearer {first}"})
        denied_catalog = await http.get(
            "/database/demo-analytics/catalog", headers={"Authorization": f"Bearer {denied}"}
        )
        assert catalog.status_code == 200
        assert catalog.json() == {"database_name": "rowside_demo", "columns": []}
        assert denied_catalog.status_code == 404


async def _check_cross_resource_export() -> None:
    sessions = ViewerSessions(b"k" * 32)
    first = DatabaseResourceFactory.build(
        id="demo-analytics",
        label="Demo Analytics",
        allowed_user_ids=frozenset({"U123"}),
        username="rowside_reader",
    )
    second = first.model_copy(update={"id": "other-resource", "label": "Other Resource"})
    app = FastAPI()
    app.include_router(
        create_database_query_router(
            sessions, DatabaseResourceRegistry(resources=(first, second)), _TwoResourceClient()
        )
    )
    bearer = sessions.exchange(sessions.issue_launch(DatabaseViewerScope(team_id="T123", user_id="U123"))).token
    headers = {"Authorization": f"Bearer {bearer}"}
    async with httpx2.AsyncClient(transport=httpx2.ASGITransport(app=app), base_url="http://test") as http:
        for resource_id in (first.id, second.id):
            run = await http.post(
                "/database/query/run",
                headers=headers,
                json={"resource_id": resource_id, "sql": "SELECT 1", "start_row": 0, "end_row": 1},
            )
            assert run.status_code == 200
        export = await http.post(
            "/database/query/export/csv",
            headers=headers,
            json={"resource_id": first.id, "result_id": "a" * 32},
        )
        assert export.status_code == 200, export.text
        download = await http.get(export.json()["download_path"])
        assert download.status_code == 200
        assert "demo-analytics" in download.text
        wrong_result = await http.post(
            "/database/query/export/csv",
            headers=headers,
            json={"resource_id": second.id, "result_id": "a" * 32},
        )
        assert wrong_result.status_code == 409
