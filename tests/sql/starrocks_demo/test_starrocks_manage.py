"""Keep local PostgreSQL and StarRocks grants in the same private registry."""

import json
import sys
from pathlib import Path

import pytest

from sql.starrocks_demo import manage
from tests.factories.db_resource import DatabaseResourceFactory


@pytest.fixture
def registry_path(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    secret = tmp_path / "reader.secret"
    secret.write_text("reader-password-for-tests\n", encoding="utf-8")
    registry = tmp_path / "resources.json"
    monkeypatch.setattr(manage, "READER_SECRET_PATH", secret)
    monkeypatch.setattr(manage, "RESOURCES_PATH", registry)
    monkeypatch.setattr(sys, "argv", ["starrocks-admin", "configure", "--team-id", "T123", "--user-id", "U456"])
    return registry


def test_admin_command_does_not_offer_container_lifecycle_actions(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(sys, "argv", ["starrocks-admin", "stop"])
    with pytest.raises(SystemExit, match="2"):
        manage.main()


@pytest.mark.parametrize("length", [16, 31, 32, 40])
def test_configure_appends_starrocks_without_changing_postgres_grant(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, length: int
) -> None:
    secret = tmp_path / "starrocks.secret"
    password = "s" * length
    secret.write_text(password, encoding="utf-8")
    registry = tmp_path / "resources.json"
    postgres = {
        "id": "demo-analytics",
        "label": "Demo Analytics",
        "kind": "postgres",
        "team_id": "T123",
        "allowed_user_ids": ["U123"],
        "host": "db",
        "port": 5432,
        "database": "rowside_demo",
        "username": "reader",
        "password_file": "pg.secret",
        "docker_network": "rowside-pg-demo_database",
        "transport": "isolated_local",
    }
    registry.write_text(json.dumps({"resources": [postgres]}), encoding="utf-8")
    monkeypatch.setattr(manage, "READER_SECRET_PATH", secret)
    monkeypatch.setattr(manage, "RESOURCES_PATH", registry)
    monkeypatch.setattr(sys, "argv", ["starrocks-admin", "configure", "--team-id", "T123", "--user-id", "U456"])

    assert manage.main() == 0

    resources = json.loads(registry.read_text(encoding="utf-8"))["resources"]
    assert resources[0] == postgres
    assert resources[1]["kind"] == "starrocks"
    assert resources[1]["allowed_user_ids"] == ["U456"]
    assert resources[1]["transport"] == "starrocks_demo"
    assert password not in registry.read_text(encoding="utf-8")
    with pytest.raises(ValueError, match="already exists"):
        manage._configure("T123", "U456")


@pytest.mark.parametrize("password", ["a" * 15, "invalid!" * 4])
def test_configure_rejects_invalid_reader_password_before_writing_registry(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, password: str
) -> None:
    secret = tmp_path / "reader.secret"
    secret.write_text(password, encoding="utf-8")
    registry = tmp_path / "resources.json"
    original = '{"resources": []}\n'
    registry.write_text(original, encoding="utf-8")
    monkeypatch.setattr(manage, "READER_SECRET_PATH", secret)
    monkeypatch.setattr(manage, "RESOURCES_PATH", registry)

    with pytest.raises(ValueError, match="StarRocks reader password"):
        manage._configure("T123", "U123")

    assert registry.read_text(encoding="utf-8") == original
    assert secret.read_text(encoding="utf-8") == password


@pytest.mark.parametrize(
    "document",
    [
        "null",
        "[]",
        '"test-private-value"',
        "123",
        "true",
        "{",
        '{"resources": {}}',
        '{"resources": [null]}',
        '{"resources": [{"id": "other", "team_id": "T123", "password": "test-private-value"}]}',
    ],
    ids=[
        "null",
        "array",
        "string",
        "number",
        "boolean",
        "invalid-json",
        "invalid-resources",
        "invalid-resource",
        "secret-field",
    ],
)
def test_invalid_registry_returns_a_cli_error_without_echoing_or_rewriting_it(
    registry_path: Path, capsys: pytest.CaptureFixture[str], document: str
) -> None:
    registry_path.write_text(document, encoding="utf-8")
    original = registry_path.read_bytes()
    secret = manage.READER_SECRET_PATH.read_bytes()

    assert manage.main() == 1

    output = capsys.readouterr()
    assert output.out == ""
    assert "The local database registry is invalid" in output.err
    assert "test-private-value" not in output.err
    assert registry_path.read_bytes() == original
    assert manage.READER_SECRET_PATH.read_bytes() == secret


@pytest.mark.parametrize(
    "document", [None, "{}", '{"resources": []}'], ids=["absent", "default-empty", "explicit-empty"]
)
def test_configure_creates_the_first_grant_in_an_empty_registry(registry_path: Path, document: str | None) -> None:
    if document is not None:
        registry_path.write_text(document, encoding="utf-8")

    assert manage.main() == 0

    resources = json.loads(registry_path.read_text(encoding="utf-8"))["resources"]
    assert len(resources) == 1
    assert resources[0]["id"] == "starrocks-demo"
    assert resources[0]["allowed_user_ids"] == ["U456"]


def test_configure_preserves_existing_json_values(registry_path: Path) -> None:
    existing = DatabaseResourceFactory.build(id="existing").model_dump(mode="json")
    existing.pop("kind")
    existing["port"] = "5432"
    existing["allowed_user_ids"] = ["U456", "U123"]
    registry_path.write_text(json.dumps({"resources": [existing]}), encoding="utf-8")

    assert manage.main() == 0

    resources = json.loads(registry_path.read_text(encoding="utf-8"))["resources"]
    assert resources[0] == existing
    assert len(resources) == 2


@pytest.mark.parametrize(
    ("team_id", "resource_id", "message"),
    [("T999", "existing", "another workspace"), ("T123", "starrocks-demo", "already exists")],
)
def test_configure_preserves_existing_registry_when_the_grant_conflicts(
    registry_path: Path, capsys: pytest.CaptureFixture[str], team_id: str, resource_id: str, message: str
) -> None:
    existing = DatabaseResourceFactory.build(team_id=team_id, id=resource_id).model_dump(mode="json")
    registry_path.write_text(json.dumps({"resources": [existing]}), encoding="utf-8")
    original = registry_path.read_bytes()

    assert manage.main() == 1

    assert message in capsys.readouterr().err
    assert registry_path.read_bytes() == original


def test_configure_rechecks_capacity_after_appending(registry_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    resources = [DatabaseResourceFactory.build(id=f"existing-{index}").model_dump(mode="json") for index in range(64)]
    resources[0].pop("username")
    resources[0] = {"username": "LEAK", **resources[0]}
    registry_path.write_text(json.dumps({"resources": resources}), encoding="utf-8")
    original = registry_path.read_bytes()

    assert manage.main() == 1

    output = capsys.readouterr()
    assert "registry is full" in output.err
    assert "LEAK" not in output.err
    assert output.out == ""
    assert registry_path.read_bytes() == original


@pytest.mark.parametrize(("team_id", "user_id"), [("invalid-team", "U123"), ("T123", "invalid-user")])
def test_configure_rejects_invalid_new_ids_without_echoing_or_writing_them(
    registry_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str], team_id: str, user_id: str
) -> None:
    registry_path.write_text('{"resources": []}\n', encoding="utf-8")
    original = registry_path.read_bytes()
    monkeypatch.setattr(sys, "argv", ["starrocks-admin", "configure", "--team-id", team_id, "--user-id", user_id])

    assert manage.main() == 1

    output = capsys.readouterr()
    assert "StarRocks grant is invalid" in output.err
    assert team_id not in output.err
    assert user_id not in output.err
    assert output.out == ""
    assert registry_path.read_bytes() == original
