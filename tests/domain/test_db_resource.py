"""Check configured database resources and their Slack user grants."""

import json
import traceback
from pathlib import Path

import pytest

from rowside.domain.db_resource import (
    DatabaseResource,
    DatabaseResourceRegistry,
    database_scope_key,
    load_database_resources,
)


def test_registry_lists_only_granted_public_source_details(tmp_path: Path) -> None:
    config = _config(tmp_path)
    registry = load_database_resources(tmp_path, config, expected_team_id="T123")

    assert [source.model_dump() for source in registry.allowed("T123", "U123")] == [
        {"id": "demo-analytics", "label": "Demo Analytics", "kind": "postgres"}
    ]
    assert registry.allowed("T123", "U999") == ()
    assert registry.allowed("T999", "U123") == ()
    assert registry.require("demo-analytics", "T123", "U123").host == "db"
    for resource_id, team_id, user_id in (
        ("demo-analytics", "T123", "U999"),
        ("demo-analytics", "T999", "U123"),
        ("not-configured", "T123", "U123"),
    ):
        with pytest.raises(LookupError, match="unavailable"):
            registry.require(resource_id, team_id, user_id)


def test_registry_is_optional_but_a_configured_file_must_exist(tmp_path: Path) -> None:
    assert load_database_resources(tmp_path, None).resources == ()
    with pytest.raises(ValueError, match="file is unavailable"):
        load_database_resources(tmp_path, tmp_path / "missing.json")


def test_registry_rejects_missing_secret_and_wrong_team(tmp_path: Path) -> None:
    config = _config(tmp_path)
    (tmp_path / "reader.secret").unlink()
    with pytest.raises(ValueError, match="secret file is unavailable"):
        load_database_resources(tmp_path, config)

    (tmp_path / "reader.secret").write_text("fictional", encoding="utf-8")
    with pytest.raises(ValueError, match="different Slack team"):
        load_database_resources(tmp_path, config, expected_team_id="T999")


def test_registry_rejects_unsafe_local_endpoint_and_duplicate_ids(tmp_path: Path) -> None:
    config = _config(tmp_path)
    data = json.loads(config.read_text(encoding="utf-8"))
    data["resources"][0]["host"] = "other.example"
    with pytest.raises(ValueError, match="isolated local demo"):
        DatabaseResourceRegistry.model_validate(data)

    data["resources"][0]["host"] = "db"
    data["resources"].append(dict(data["resources"][0]))
    with pytest.raises(ValueError, match="must be unique"):
        DatabaseResourceRegistry.model_validate(data)


def test_starrocks_resource_has_distinct_public_kind_and_requires_verified_tls() -> None:
    fields = {
        "id": "warehouse",
        "label": "Warehouse",
        "kind": "starrocks",
        "team_id": "T123",
        "allowed_user_ids": ["U123"],
        "host": "starrocks.example.com",
        "port": 9030,
        "database": "d" * 256,
        "username": "reader",
        "password_file": "reader.secret",
        "docker_network": "rowside-starrocks",
        "transport": "verify_full",
    }
    resource = DatabaseResource.model_validate(fields)
    registry = DatabaseResourceRegistry(resources=(resource,))

    assert [item.model_dump() for item in registry.allowed("T123", "U123")] == [
        {"id": "warehouse", "label": "Warehouse", "kind": "starrocks"}
    ]
    assert registry.allowed("T123", "U999") == ()
    with pytest.raises(LookupError, match="unavailable"):
        registry.require("warehouse", "T123", "U999")
    with pytest.raises(ValueError, match="verified TLS"):
        DatabaseResource.model_validate({**fields, "transport": "isolated_local"})
    with pytest.raises(ValueError, match="PostgreSQL database name"):
        DatabaseResource.model_validate({**fields, "kind": "postgres"})
    with pytest.raises(ValueError, match="system databases"):
        DatabaseResource.model_validate({**fields, "database": "information_schema"})
    assert database_scope_key("warehouse", "starrocks") == "db:starrocks:warehouse"
    assert database_scope_key("warehouse", "postgres") == "db:warehouse"


def test_starrocks_plaintext_is_confined_to_its_named_demo_network() -> None:
    fields = {
        "id": "warehouse",
        "label": "Warehouse",
        "kind": "starrocks",
        "team_id": "T123",
        "host": "starrocks",
        "port": 9030,
        "database": "rowside_demo",
        "username": "reader",
        "password_file": "reader.secret",
        "docker_network": "rowside-starrocks-demo_database",
        "transport": "starrocks_demo",
    }
    assert DatabaseResource.model_validate(fields).transport == "starrocks_demo"
    with pytest.raises(ValueError, match="isolated local demo"):
        DatabaseResource.model_validate({**fields, "docker_network": "rowside-pg-demo_database"})
    with pytest.raises(ValueError, match="isolated local demo"):
        DatabaseResource.model_validate({**fields, "host": "other"})
    with pytest.raises(ValueError, match="requires a StarRocks resource"):
        DatabaseResource.model_validate({**fields, "kind": "postgres"})


@pytest.mark.parametrize(
    "content",
    [b"LEAK{", b'"LEAK"', b'{"password": "LEAK"}', b'{"resources": [{"password": "LEAK"}]}', b"\xffLEAK"],
    ids=["invalid-json", "invalid-root", "unknown-field", "invalid-resource", "invalid-utf8"],
)
def test_invalid_registry_input_is_absent_from_error_tracebacks(tmp_path: Path, content: bytes) -> None:
    config = tmp_path / "resources.json"
    config.write_bytes(content)

    with pytest.raises(ValueError) as error:
        load_database_resources(tmp_path, config)

    report = "".join(traceback.format_exception(error.value))
    assert "LEAK" not in report
    assert str(error.value) == "Configured database resource file is invalid"
    assert config.read_bytes() == content


@pytest.mark.parametrize("absolute_secret", [False, True], ids=["relative-secret", "absolute-secret"])
def test_secret_paths_follow_checkout_when_registry_and_cwd_are_elsewhere(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, absolute_secret: bool
) -> None:
    root = tmp_path / "checkout"
    root.mkdir()
    config = _config(root)
    data = json.loads(config.read_text(encoding="utf-8"))
    if absolute_secret:
        data["resources"][0]["password_file"] = str(root / "reader.secret")
    profile = root / "profiles" / "resources.json"
    profile.parent.mkdir()
    profile.write_text(json.dumps(data), encoding="utf-8")
    elsewhere = tmp_path / "working-directory"
    elsewhere.mkdir()
    monkeypatch.chdir(elsewhere)

    registry = load_database_resources(root, Path("profiles/resources.json"), expected_team_id="T123")

    resource = registry.require("demo-analytics", "T123", "U123")
    assert resource.password_file == Path(data["resources"][0]["password_file"])


def test_verify_full_supports_forwarder_and_ca_cert_with_strict_validation(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    (tmp_path / "reader.secret").write_text("fictional", encoding="utf-8")
    ca_file = tmp_path / "ca.pem"
    ca_file.write_text("-----BEGIN CERTIFICATE-----\nTEST\n-----END CERTIFICATE-----\n", encoding="utf-8")
    base = {
        "id": "prod-pg",
        "label": "Prod Postgres",
        "kind": "postgres",
        "team_id": "T123",
        "allowed_user_ids": ["U123"],
        "host": "db.corp.example.com",
        "port": 25060,
        "connect_host": "egress-prod-pg",
        "connect_port": 15432,
        "database": "analytics",
        "username": "reader",
        "password_file": "reader.secret",
        "ca_cert_file": "ca.pem",
        "docker_network": "rowside-egress-prod-pg",
        "transport": "verify_full",
    }
    resource = DatabaseResource.model_validate(base)
    assert resource.connect_host == "egress-prod-pg"
    assert resource.connect_port == 15432
    assert resource.ca_cert_file == Path("ca.pem")
    assert "ca.pem" not in repr(resource)
    assert "reader.secret" not in repr(resource)

    without_connect_port = DatabaseResource.model_validate({k: v for k, v in base.items() if k != "connect_port"})
    assert without_connect_port.connect_host == "egress-prod-pg"
    assert without_connect_port.connect_port is None

    with pytest.raises(ValueError, match="connect_port requires connect_host"):
        DatabaseResource.model_validate({k: v for k, v in base.items() if k != "connect_host"})
    with pytest.raises(ValueError, match="verify_full"):
        DatabaseResource.model_validate(
            {
                **base,
                "host": "db",
                "docker_network": "rowside-pg-demo_database",
                "transport": "isolated_local",
                "ca_cert_file": None,
            }
        )
    with pytest.raises(ValueError, match="verify_full"):
        DatabaseResource.model_validate(
            {
                **base,
                "host": "db",
                "docker_network": "rowside-pg-demo_database",
                "transport": "isolated_local",
                "connect_host": None,
                "connect_port": None,
            }
        )
    with pytest.raises(ValueError):
        DatabaseResource.model_validate({**base, "connect_host": "-invalid"})

    registry_file = tmp_path / "resources.json"
    registry_file.write_text(json.dumps({"resources": [base]}), encoding="utf-8")
    loaded = load_database_resources(tmp_path, registry_file, expected_team_id="T123")
    assert loaded.require("prod-pg", "T123", "U123") == resource

    ca_file.unlink()
    with pytest.raises(ValueError, match="CA certificate file is unavailable"):
        load_database_resources(tmp_path, registry_file, expected_team_id="T123")

    ca_file.write_text("-----BEGIN CERTIFICATE-----\nTEST\n-----END CERTIFICATE-----\n", encoding="utf-8")
    original_is_symlink = Path.is_symlink
    monkeypatch.setattr(Path, "is_symlink", lambda self: True if self == ca_file else original_is_symlink(self))
    with pytest.raises(ValueError, match="CA certificate file is unavailable"):
        load_database_resources(tmp_path, registry_file, expected_team_id="T123")


def _config(root: Path) -> Path:
    (root / "reader.secret").write_text("fictional", encoding="utf-8")
    config = root / "resources.json"
    config.write_text(
        json.dumps(
            {
                "resources": [
                    {
                        "id": "demo-analytics",
                        "label": "Demo Analytics",
                        "kind": "postgres",
                        "team_id": "T123",
                        "allowed_user_ids": ["U123"],
                        "host": "db",
                        "port": 5432,
                        "database": "rowside_demo",
                        "username": "rowside_reader",
                        "password_file": "reader.secret",
                        "docker_network": "rowside-pg-demo_database",
                        "transport": "isolated_local",
                    }
                ]
            }
        ),
        encoding="utf-8",
    )
    return config
