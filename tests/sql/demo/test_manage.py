"""Check the demo database's secret and reset boundaries."""

import subprocess
import sys
from pathlib import Path
from typing import Any

import pytest

from sql.demo import manage as pg_demo


def test_secret_file_is_generated_once_and_not_printed(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    path = tmp_path / "pg-demo.env"
    monkeypatch.setattr(pg_demo, "SECRETS_PATH", path)

    first = pg_demo._load_passwords(create=True)
    second = pg_demo._load_passwords(create=True)

    assert first == second
    assert len(first["ROWSIDE_PG_ADMIN_PASSWORD"]) >= 32
    assert len(first["ROWSIDE_PG_READER_PASSWORD"]) >= 32
    assert first["ROWSIDE_PG_ADMIN_PASSWORD"] != first["ROWSIDE_PG_READER_PASSWORD"]
    assert len(path.read_text(encoding="utf-8").splitlines()) == 2


def test_reset_action_removes_only_the_demo_volume_then_restarts(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(sys, "argv", ["pg-demo", "reset"])
    passwords = {"ROWSIDE_PG_ADMIN_PASSWORD": "admin-private", "ROWSIDE_PG_READER_PASSWORD": "reader-private"}
    monkeypatch.setattr(pg_demo, "_load_passwords", lambda **kwargs: passwords)
    actions: list[tuple[str, ...]] = []
    monkeypatch.setattr(pg_demo, "_compose", lambda _passwords, *args: actions.append(args))
    monkeypatch.setattr(pg_demo, "_start", lambda _passwords: actions.append(("start",)))

    assert pg_demo.main() == 0
    assert actions == [("down", "--volumes"), ("start",)]


def test_compose_command_targets_only_the_demo_project(monkeypatch: pytest.MonkeyPatch) -> None:
    observed: list[tuple[list[str], dict[str, str]]] = []

    def fake_run(command: list[str], **kwargs: Any) -> subprocess.CompletedProcess[bytes]:
        observed.append((command, kwargs["env"]))
        return subprocess.CompletedProcess(command, 0, b"", b"")

    monkeypatch.setattr(subprocess, "run", fake_run)
    passwords = {"ROWSIDE_PG_ADMIN_PASSWORD": "admin-private", "ROWSIDE_PG_READER_PASSWORD": "reader-private"}

    pg_demo._compose(passwords, "down", "--volumes")

    command, environment = observed[0]
    assert command[:6] == [
        "docker",
        "compose",
        "--project-name",
        "rowside-pg-demo",
        "--file",
        str(pg_demo.COMPOSE_PATH),
    ]
    assert command[-2:] == ["down", "--volumes"]
    assert all("private" not in part for part in command)
    assert environment["ROWSIDE_PG_ADMIN_PASSWORD"] == "admin-private"


def test_reader_password_is_sent_only_through_stdin(monkeypatch: pytest.MonkeyPatch) -> None:
    observed: list[tuple[bytes, tuple[str, ...]]] = []

    def fake_compose(_passwords: dict[str, str], payload: bytes, *args: str) -> subprocess.CompletedProcess[bytes]:
        observed.append((payload, args))
        return subprocess.CompletedProcess(args, 0, b"400\n", b"")

    monkeypatch.setattr(pg_demo, "_compose_with_input", fake_compose)
    passwords = {"ROWSIDE_PG_ADMIN_PASSWORD": "admin-private", "ROWSIDE_PG_READER_PASSWORD": "reader-private"}

    result = pg_demo._reader_query(passwords, "SELECT count(*) FROM demo.orders;")

    assert result.returncode == 0
    payload, args = observed[0]
    assert payload.startswith(b"reader-private\nSELECT count(*) FROM demo.orders;")
    assert all("reader-private" not in part for part in args)


def test_up_reapplies_other_database_connect_restrictions(monkeypatch: pytest.MonkeyPatch) -> None:
    bootstrap: list[str] = []

    def fake_compose_with_input(
        _passwords: dict[str, str], payload: bytes, *args: str
    ) -> subprocess.CompletedProcess[bytes]:
        bootstrap.append(payload.decode("utf-8"))
        return subprocess.CompletedProcess(args, 0, b"", b"")

    monkeypatch.setattr(
        pg_demo,
        "_compose",
        lambda _passwords, *args: subprocess.CompletedProcess(args, 0, b"", b""),
    )
    monkeypatch.setattr(pg_demo, "_compose_with_input", fake_compose_with_input)
    monkeypatch.setattr(pg_demo, "_write_private_file", lambda *_args: None)
    monkeypatch.setattr(pg_demo, "_verify_reader", lambda _passwords: None)
    monkeypatch.setattr(pg_demo, "_probe_network", lambda: None)

    pg_demo._start({"ROWSIDE_PG_ADMIN_PASSWORD": "admin-private", "ROWSIDE_PG_READER_PASSWORD": "reader-private"})

    assert "REVOKE CONNECT ON DATABASE postgres, template1 FROM PUBLIC;" in bootstrap[0]


def test_reader_check_rejects_access_to_other_databases(monkeypatch: pytest.MonkeyPatch) -> None:
    def fake_reader_query(
        _passwords: dict[str, str], sql: str, *, database: str = "rowside_demo"
    ) -> subprocess.CompletedProcess[bytes]:
        if database == "postgres":
            return subprocess.CompletedProcess(["psql"], 0, b"postgres\n", b"")
        if "demo.customers" in sql:
            return subprocess.CompletedProcess(["psql"], 0, b"30\n", b"")
        if "demo.orders" in sql:
            return subprocess.CompletedProcess(["psql"], 0, b"400\n", b"")
        if "demo.order_items" in sql:
            return subprocess.CompletedProcess(["psql"], 0, b"800\n", b"")
        return subprocess.CompletedProcess(["psql"], 0, b"0\n", b"")

    monkeypatch.setattr(pg_demo, "_reader_query", fake_reader_query)
    monkeypatch.setattr(pg_demo, "_verify_container_limits", lambda _passwords: None)

    with pytest.raises(ValueError, match="outside rowside_demo"):
        pg_demo._verify_reader({"ROWSIDE_PG_READER_PASSWORD": "reader-private"})


def test_demo_check_rejects_a_container_without_memory_limits(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(
        pg_demo,
        "_compose",
        lambda _passwords, *_args: subprocess.CompletedProcess(["docker", "compose"], 0, b"demo-container\n", b""),
    )
    monkeypatch.setattr(
        subprocess,
        "run",
        lambda command, **_kwargs: subprocess.CompletedProcess(
            command, 0, b'[{"HostConfig":{"Memory":0,"MemorySwap":0}}]', b""
        ),
    )

    with pytest.raises(ValueError, match="memory cap is inactive"):
        pg_demo._verify_container_limits({"ROWSIDE_PG_ADMIN_PASSWORD": "private"})


def test_network_probe_rejects_a_default_route(monkeypatch: pytest.MonkeyPatch) -> None:
    calls: list[list[str]] = []

    def fake_run(command: list[str], **kwargs: Any) -> subprocess.CompletedProcess[bytes]:
        calls.append(command)
        if command[:3] == ["docker", "network", "inspect"]:
            return subprocess.CompletedProcess(
                command,
                0,
                b'[{"Internal":true,"EnableIPv6":false,"Options":{"com.docker.network.bridge.gateway_mode_ipv4":"isolated"}}]',
                b"",
            )
        return subprocess.CompletedProcess(command, 13, b"A default IPv4 route exists\n", b"")

    monkeypatch.setattr(subprocess, "run", fake_run)

    with pytest.raises(ValueError, match="A default IPv4 route exists"):
        pg_demo._probe_network()

    assert calls[1][:5] == ["docker", "run", "--rm", "--network", pg_demo.NETWORK_NAME]
