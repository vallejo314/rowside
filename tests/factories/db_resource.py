"""Build valid PostgreSQL and StarRocks resources with unique implicit IDs."""

from itertools import count
from pathlib import Path

from polyfactory import Use
from polyfactory.factories.pydantic_factory import ModelFactory

from rowside.domain.db_resource import LOCAL_DEMO_NETWORK, DatabaseResource

_resource_ids = count(1)


class DatabaseResourceFactory(ModelFactory[DatabaseResource]):
    id = Use(lambda: f"resource-{next(_resource_ids)}")
    label = "Test Resource"
    kind = "postgres"
    team_id = "T123"
    allowed_user_ids: frozenset[str] = frozenset()
    host = "db"
    port = 5432
    database = "rowside_demo"
    username = "reader"
    password_file = Path("unused")
    docker_network = LOCAL_DEMO_NETWORK
    transport = "isolated_local"


class StarRocksResourceFactory(DatabaseResourceFactory):
    kind = "starrocks"
    host = "starrocks.example.com"
    port = 9030
    database = "analytics"
    docker_network = "rowside-starrocks"
    transport = "verify_full"
