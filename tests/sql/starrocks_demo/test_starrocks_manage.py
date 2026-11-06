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


def test_configure_appends_starrocks_without_changing_postgres_grant(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    secret = tmp_path / "starrocks.secret"
    secret.write_text("s" * 40, encoding="utf-8")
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

    manage._configure("T123", "U456")

    resources = json.loads(registry.read_text(encoding="utf-8"))["resources"]
    assert resources[0] == postgres
    assert resources[1]["kind"] == "starrocks"
    assert resources[1]["allowed_user_ids"] == ["U456"]
    assert resources[1]["transport"] == "starrocks_demo"
    assert "s" * 40 not in registry.read_text(encoding="utf-8")
    with pytest.raises(ValueError, match="already exists"):
        manage._configure("T123", "U456")


def test_bootstrap_reapplies_reader_password(monkeypatch: pytest.MonkeyPatch) -> None:
    statements: list[str] = []

    def query(sql: str) -> subprocess.CompletedProcess[bytes]:
        statements.append(sql)
        if sql.startswith("SHOW COLUMNS"):
            columns = b"".join(
                f"{name}\t{'BOOLEAN' if name == 'priority' else 'VARCHAR'}\n".encode()
                for name, _ in manage.ORDER_COLUMNS
            )
            return subprocess.CompletedProcess(args=[], returncode=0, stdout=columns)
        return subprocess.CompletedProcess(args=[], returncode=0, stdout=b"240\n")

    monkeypatch.setattr(manage, "_admin_query", query)
    manage._bootstrap("rotated-secret")

    assert any("ALTER USER 'rowside_reader'@'%' IDENTIFIED BY 'rotated-secret'" in sql for sql in statements)


def test_start_waits_for_compose_health_before_bootstrap(monkeypatch: pytest.MonkeyPatch) -> None:
    actions: list[tuple[str, ...]] = []
    monkeypatch.setattr(manage, "_reader_password", lambda **_kwargs: "private-secret")
    monkeypatch.setattr(manage, "_compose", lambda *args: actions.append(args))
    monkeypatch.setattr(manage, "_bootstrap", lambda _secret: actions.append(("bootstrap",)))
    monkeypatch.setattr(manage, "_check", lambda: actions.append(("check",)))

    manage._start()

    assert actions == [
        ("config", "--quiet"),
        ("up", "--detach", "--wait", "--wait-timeout", "240"),
        ("bootstrap",),
        ("check",),
    ]
