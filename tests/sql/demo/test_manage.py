"""Check PostgreSQL reader inspection and local configuration boundaries."""

import subprocess
import sys
from pathlib import Path
from typing import Any

import pytest

from sql.demo import manage as pg_demo


def test_cli_does_not_offer_container_lifecycle_actions(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(sys, "argv", ["postgres-admin", "reset"])
    with pytest.raises(SystemExit, match="2"):
        pg_demo.main()


def test_check_uses_the_compose_reader_password(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    secret = tmp_path / "reader.secret"
    secret.write_text("reader-secret-for-local-compose\n", encoding="utf-8")
    monkeypatch.setattr(pg_demo, "READER_SECRET_PATH", secret)
    monkeypatch.setattr(sys, "argv", ["postgres-admin", "check"])
    passwords: list[str] = []
    monkeypatch.setattr(pg_demo, "_verify_reader", passwords.append)

    assert pg_demo.main() == 0
    assert passwords == ["reader-secret-for-local-compose"]


def test_compose_command_targets_only_the_demo_project(monkeypatch: pytest.MonkeyPatch) -> None:
    observed: list[tuple[list[str], bool]] = []

    def fake_run(command: list[str], **kwargs: Any) -> subprocess.CompletedProcess[bytes]:
        observed.append((command, kwargs["check"]))
        return subprocess.CompletedProcess(command, 0, b"", b"")

    monkeypatch.setattr(subprocess, "run", fake_run)
    pg_demo._compose("ps", "-q", "db")

    command, checked = observed[0]
    assert command[:6] == [
        "docker",
        "compose",
        "--project-name",
        "rowside-pg-demo",
        "--file",
        str(pg_demo.COMPOSE_PATH),
    ]
    assert command[-3:] == ["ps", "-q", "db"]
    assert checked is True


def test_reader_password_is_sent_only_through_stdin(monkeypatch: pytest.MonkeyPatch) -> None:
    observed: list[tuple[list[str], bytes, bool]] = []

    def fake_run(command: list[str], **kwargs: Any) -> subprocess.CompletedProcess[bytes]:
        observed.append((command, kwargs["input"], kwargs["check"]))
        return subprocess.CompletedProcess(command, 0, b"400\n", b"")

    monkeypatch.setattr(subprocess, "run", fake_run)
    result = pg_demo._reader_query("reader-private", "SELECT count(*) FROM demo.orders;")

    assert result.returncode == 0
    command, payload, checked = observed[0]
    assert payload.startswith(b"reader-private\nSELECT count(*) FROM demo.orders;")
    assert all("reader-private" not in part for part in command)
    assert checked is False


def test_reader_check_rejects_access_to_other_databases(monkeypatch: pytest.MonkeyPatch) -> None:
    def fake_reader_query(
        _password: str, sql: str, *, database: str = "rowside_demo"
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
    monkeypatch.setattr(pg_demo, "_verify_container_limits", lambda: None)

    with pytest.raises(ValueError, match="outside rowside_demo"):
        pg_demo._verify_reader("reader-private")


@pytest.mark.parametrize("probe", ["INSERT INTO", "CREATE TABLE", "SELECT * FROM pg_authid"])
@pytest.mark.parametrize(
    ("returncode", "stderr"),
    [(0, b""), (0, b"permission denied"), (1, b"syntax error")],
    ids=["allowed", "successful-exit-with-denial-text", "unrelated-failure"],
)
def test_reader_check_requires_permission_denials(
    monkeypatch: pytest.MonkeyPatch, probe: str, returncode: int, stderr: bytes
) -> None:
    counts = {
        "SELECT count(*) FROM demo.customers;": b"30\n",
        "SELECT count(*) FROM demo.orders;": b"400\n",
        "SELECT count(*) FROM demo.order_items;": b"800\n",
    }

    def fake_reader_query(
        _password: str, sql: str, *, database: str = "rowside_demo"
    ) -> subprocess.CompletedProcess[bytes]:
        if database != "rowside_demo":
            return subprocess.CompletedProcess(["psql"], 1, b"", b"permission denied for database")
        if probe in sql:
            return subprocess.CompletedProcess(["psql"], returncode, b"", stderr)
        if sql in counts:
            return subprocess.CompletedProcess(["psql"], 0, counts[sql], b"")
        if sql.startswith("SELECT count(*)"):
            return subprocess.CompletedProcess(["psql"], 0, b"0\n", b"")
        return subprocess.CompletedProcess(["psql"], 1, b"", b"permission denied")

    monkeypatch.setattr(pg_demo, "_reader_query", fake_reader_query)
    monkeypatch.setattr(pg_demo, "_verify_container_limits", lambda: None)

    with pytest.raises(ValueError, match="broader privileges"):
        pg_demo._verify_reader("reader-private")


def test_demo_check_rejects_a_container_without_memory_limits(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(
        pg_demo,
        "_compose",
        lambda *_args: subprocess.CompletedProcess(["docker", "compose"], 0, b"demo-container\n", b""),
    )
    monkeypatch.setattr(
        subprocess,
        "run",
        lambda command, **_kwargs: subprocess.CompletedProcess(
            command, 0, b'[{"HostConfig":{"Memory":0,"MemorySwap":0}}]', b""
        ),
    )

    with pytest.raises(ValueError, match="memory cap is inactive"):
        pg_demo._verify_container_limits()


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
