"""Keep local PostgreSQL and StarRocks grants in the same private registry."""

import json
import subprocess
import sys
from pathlib import Path

import pytest

from sql.starrocks_demo import manage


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


def test_start_waits_for_compose_health_before_bootstrap(monkeypatch: pytest.MonkeyPatch) -> None:
    actions: list[tuple[str, ...]] = []
    monkeypatch.setattr(manage, "_reader_password", lambda **_kwargs: "private-secret")
    monkeypatch.setattr(manage, "_compose", lambda *args: actions.append(args))
    monkeypatch.setattr(manage, "prepare_database", lambda _query, _secret: actions.append(("bootstrap",)))
    monkeypatch.setattr(manage, "_check", lambda: actions.append(("check",)))

    manage._start()

    assert actions == [
        ("config", "--quiet"),
        ("up", "--detach", "--wait", "--wait-timeout", "240"),
        ("bootstrap",),
        ("check",),
    ]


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


def test_reader_check_rejects_a_table_name_mistaken_for_access_denial(monkeypatch: pytest.MonkeyPatch) -> None:
    def reader_query(_password: str, statement: str) -> subprocess.CompletedProcess[bytes]:
        if statement.startswith("SELECT count"):
            return subprocess.CompletedProcess([], 0, b"240\n", b"")
        if statement.startswith("CREATE"):
            return subprocess.CompletedProcess([], 1, b"", b"Table 'denied' already exists")
        if statement.startswith("SELECT *"):
            return subprocess.CompletedProcess([], 1, b"", b"Access denied")
        return subprocess.CompletedProcess([], 0, b"StarRocks", b"")

    monkeypatch.setattr(manage, "_check_network", lambda: None)
    monkeypatch.setattr(manage, "_reader_password", lambda **_kwargs: "reader-password-for-tests")
    monkeypatch.setattr(manage, "is_starrocks_fingerprint", lambda *_args: True)
    monkeypatch.setattr(manage, "_reader_query", reader_query)

    with pytest.raises(ValueError, match="write privileges"):
        manage._check()
