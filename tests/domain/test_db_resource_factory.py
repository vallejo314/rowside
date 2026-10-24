"""Check database resource validity and unique implicit IDs."""

import pytest
from pydantic import ValidationError

from rowside.domain.db_resource import LOCAL_DEMO_NETWORK, DatabaseResourceRegistry
from tests.factories.db_resource import DatabaseResourceFactory, StarRocksResourceFactory


def test_database_resource_factories_build_distinct_valid_profiles() -> None:
    postgres = DatabaseResourceFactory.build()
    starrocks = StarRocksResourceFactory.build()
    another_postgres = DatabaseResourceFactory.build()

    assert postgres.kind == "postgres"
    assert (postgres.host, postgres.docker_network, postgres.transport) == (
        "db",
        LOCAL_DEMO_NETWORK,
        "isolated_local",
    )
    assert starrocks.kind == "starrocks"
    assert (starrocks.host, starrocks.docker_network, starrocks.transport) == (
        "starrocks.example.com",
        "rowside-starrocks",
        "verify_full",
    )
    assert postgres.allowed_user_ids == starrocks.allowed_user_ids == frozenset()
    assert len({postgres.id, starrocks.id, another_postgres.id}) == 3
    resources = (postgres, starrocks, another_postgres)
    numbers = [int(resource.id.removeprefix("resource-")) for resource in resources]
    assert numbers == list(range(numbers[0], numbers[0] + 3))
    assert DatabaseResourceRegistry(resources=resources).resources == resources


def test_database_resource_factory_overrides_still_validate() -> None:
    before = DatabaseResourceFactory.build()
    resource = DatabaseResourceFactory.build(
        id="named-resource", label="Named Resource", allowed_user_ids=frozenset({"U123"})
    )
    after = DatabaseResourceFactory.build()
    assert resource.id == "named-resource"
    assert resource.label == "Named Resource"
    assert resource.is_allowed("T123", "U123")
    assert int(after.id.removeprefix("resource-")) == int(before.id.removeprefix("resource-")) + 1

    with pytest.raises(ValidationError, match="isolated local demo"):
        DatabaseResourceFactory.build(host="other.example.com")
    with pytest.raises(ValidationError, match="verified TLS"):
        StarRocksResourceFactory.build(transport="isolated_local")
