"""Keep direct Compose seeding aligned with the disposable integration fixture."""

import subprocess
from pathlib import Path

import pytest

from sql.starrocks_demo import compose_setup, manage


def test_compose_seed_matches_the_integration_fixture(monkeypatch: pytest.MonkeyPatch) -> None:
    assert compose_setup.ORDER_COLUMNS == manage.ORDER_COLUMNS
    assert compose_setup.ORDER_INSERT_COLUMNS == manage.ORDER_INSERT_COLUMNS
    inserts: list[str] = []

    def query(statement: str) -> subprocess.CompletedProcess[bytes]:
        if statement.startswith("INSERT INTO rowside_demo.orders"):
            inserts.append(statement)
        if statement.startswith("SHOW COLUMNS"):
            columns = (
                "order_id",
                "customer_name",
                "status",
                "amount",
                "placed_at",
                "big_value",
                "payload",
                *(name for name, _ in manage.ORDER_COLUMNS),
            )
            return subprocess.CompletedProcess(
                [],
                0,
                stdout="".join(
                    f"{name}\t{'BOOLEAN' if name == 'priority' else 'VARCHAR'}\n" for name in columns
                ).encode(),
            )
        count = b"0\n" if statement.startswith("SELECT count(*)") else b""
        return subprocess.CompletedProcess([], 0, stdout=count)

    monkeypatch.setattr(manage, "_admin_query", query)
    manage._bootstrap("reader-password")

    assert inserts == [compose_setup._fixture_insert()]
    assert inserts[0].count("parse_json(") == 240


def test_compose_setup_widens_an_existing_table(monkeypatch: pytest.MonkeyPatch) -> None:
    statements: list[str] = []
    old_columns = b"order_id\t\npayload\t\n"
    new_columns = old_columns + b"".join(
        f"{name}\t{'BOOLEAN' if name == 'priority' else 'VARCHAR'}\n".encode()
        for name, _ in compose_setup.ORDER_COLUMNS
    )

    def query(statement: str) -> subprocess.CompletedProcess[bytes]:
        statements.append(statement)
        if statement.startswith("SHOW COLUMNS"):
            return subprocess.CompletedProcess([], 0, stdout=new_columns if len(statements) > 2 else old_columns)
        return subprocess.CompletedProcess([], 0, stdout=b"")

    monkeypatch.setattr(compose_setup, "_query", query)
    compose_setup._ensure_orders_columns()
    compose_setup._ensure_orders_columns()

    assert sum(statement.startswith("ALTER TABLE") for statement in statements) == 1
    assert all(name in statements[1] for name, _ in compose_setup.ORDER_COLUMNS)


def test_compose_setup_refuses_broad_reader_access(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(compose_setup, "READER_SECRET", tmp_path / "reader.secret")
    monkeypatch.setenv("ROWSIDE_STARROCKS_READER_PASSWORD", "reader-password-for-local-tests")
    monkeypatch.setattr(compose_setup, "_run", lambda *_args, **_kwargs: None)
    monkeypatch.setattr(
        compose_setup,
        "_query",
        lambda statement: subprocess.CompletedProcess(
            [],
            0,
            stdout=(
                b"".join(
                    f"{name}\t{'BOOLEAN' if name == 'priority' else 'VARCHAR'}\n".encode()
                    for name, _ in compose_setup.ORDER_COLUMNS
                )
                if statement.startswith("SHOW COLUMNS")
                else b"240\n"
            ),
        ),
    )
    monkeypatch.setattr(
        compose_setup,
        "_reader_query",
        lambda _password, _statement: subprocess.CompletedProcess([], 0, stdout=b"240\n"),
    )

    with pytest.raises(RuntimeError, match="broader access"):
        compose_setup.main()

    assert not (tmp_path / "reader.secret").exists()
