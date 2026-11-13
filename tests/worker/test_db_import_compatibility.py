"""Preserve the public imports from the former PostgreSQL-named modules."""

import pytest

from rowside.hosted import db_client, db_query_api, pg_client, pg_query_api
from rowside.worker import db_container, db_supervisor, pg_container, pg_supervisor


@pytest.mark.parametrize(
    ("legacy", "current"),
    [
        (pg_client.DatabaseSupervisorClient, db_client.DatabaseSupervisorClient),
        (pg_query_api.DatabaseWorkerClient, db_query_api.DatabaseWorkerClient),
        (pg_query_api.create_database_query_router, db_query_api.create_database_query_router),
        (pg_container.DatabaseContainerSession, db_container.DatabaseContainerSession),
        (pg_container.PgContainerSession, db_container.DatabaseContainerSession),
        (pg_supervisor.DatabaseWorkerSupervisor, db_supervisor.DatabaseWorkerSupervisor),
    ],
)
def test_legacy_database_imports_reference_current_implementation(legacy: object, current: object) -> None:
    assert legacy is current


def test_legacy_idle_timeout_retains_the_same_value() -> None:
    assert pg_supervisor.PG_WORKER_IDLE_SECONDS == db_supervisor.DATABASE_WORKER_IDLE_SECONDS
