"""Check configured database resources and their Slack user grants."""

import json
from pathlib import Path

import pytest

from rowside.domain.db_resource import DatabaseResourceRegistry, load_database_resources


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
