"""Test database preparation with a stubbed SQL callback."""

import subprocess

import pytest

from sql.starrocks_demo import bootstrap

_COLUMNS = (
    b"order_id\tbigint\npayload\tjson\nregion\tvarchar(20)\nsales_channel\tvarchar(20)\n"
    b"quantity\tint\nshipping_cost\tdecimal(12,2)\npriority\tboolean\n"
)


def test_empty_database_is_seeded_with_named_columns_and_reader_grant() -> None:
    statements: list[str] = []
    counts = iter((b"0", b"240"))

    def query(statement: str) -> subprocess.CompletedProcess[bytes]:
        statements.append(statement)
        if statement.startswith("SHOW COLUMNS"):
            return _result(_COLUMNS)
        if statement.startswith("SELECT count(*)"):
            return _result(next(counts))
        return _result()

    bootstrap.prepare_database(query, "reader's-password")

    insert = next(statement for statement in statements if statement.startswith("INSERT INTO"))
    assert insert.startswith(
        "INSERT INTO rowside_demo.orders (order_id, customer_name, status, amount, placed_at, "
        "big_value, payload, region, sales_channel, quantity, shipping_cost, priority) VALUES "
    )
    assert insert.count("parse_json(") == 240
    assert "Café Client" in insert
    assert "ALTER USER 'rowside_reader'@'%' IDENTIFIED BY 'reader''s-password';" in statements
    assert "GRANT SELECT ON TABLE rowside_demo.orders TO USER 'rowside_reader'@'%';" in statements


@pytest.mark.parametrize("count", [b"240", b"239"])
def test_existing_rows_are_never_reseeded(count: bytes) -> None:
    statements: list[str] = []

    def query(statement: str) -> subprocess.CompletedProcess[bytes]:
        statements.append(statement)
        return _result(_COLUMNS if statement.startswith("SHOW COLUMNS") else count)

    if count == b"240":
        bootstrap.prepare_database(query, "rotated-secret")
        assert "ALTER USER 'rowside_reader'@'%' IDENTIFIED BY 'rotated-secret';" in statements
    else:
        with pytest.raises(RuntimeError, match="unexpected row count"):
            bootstrap.prepare_database(query, "rotated-secret")

    assert not any(statement.startswith("INSERT INTO") for statement in statements)


def test_missing_columns_are_added_once(monkeypatch: pytest.MonkeyPatch) -> None:
    statements: list[str] = []
    inspections = iter((b"order_id\tbigint\npayload\tjson\npriority\tboolean\n", _COLUMNS, _COLUMNS))
    monkeypatch.setattr(bootstrap, "sleep", lambda _seconds: None)

    def query(statement: str) -> subprocess.CompletedProcess[bytes]:
        statements.append(statement)
        return _result(next(inspections) if statement.startswith("SHOW COLUMNS") else b"240")

    bootstrap.prepare_database(query, "reader-password")
    bootstrap.prepare_database(query, "reader-password")

    alterations = [statement for statement in statements if statement.startswith("ALTER TABLE")]
    assert alterations == [
        "ALTER TABLE rowside_demo.orders ADD COLUMN (region VARCHAR(20) DEFAULT 'North', "
        "sales_channel VARCHAR(20) DEFAULT 'Online', quantity INT DEFAULT '1', "
        "shipping_cost DECIMAL(12,2) DEFAULT '0.00');"
    ]


@pytest.mark.parametrize("error", [b"no available capacity", b"syntax error"])
def test_only_starting_backend_errors_are_retried(error: bytes, monkeypatch: pytest.MonkeyPatch) -> None:
    attempts = 0
    waits: list[float] = []
    monkeypatch.setattr(bootstrap, "sleep", waits.append)

    def query(statement: str) -> subprocess.CompletedProcess[bytes]:
        nonlocal attempts
        if statement.startswith("CREATE TABLE IF NOT EXISTS rowside_demo.orders"):
            attempts += 1
            if attempts == 1:
                return subprocess.CompletedProcess([], 1, stdout=b"", stderr=error)
        return _result(_COLUMNS if statement.startswith("SHOW COLUMNS") else b"240")

    if error == b"no available capacity":
        bootstrap.prepare_database(query, "reader-password")
        assert attempts == 2
        assert waits == [3]
    else:
        with pytest.raises(RuntimeError, match="syntax error"):
            bootstrap.prepare_database(query, "reader-password")
        assert attempts == 1
        assert waits == []


def test_incomplete_priority_copy_does_not_replace_the_original_table() -> None:
    statements: list[str] = []
    counts = iter((b"0", b"240", b"239"))

    def query(statement: str) -> subprocess.CompletedProcess[bytes]:
        statements.append(statement)
        if statement.startswith("SHOW COLUMNS"):
            return _result(_COLUMNS.replace(b"priority\tboolean", b"priority\tvarchar(12)"))
        if statement.startswith("SELECT count(*)"):
            return _result(next(counts))
        return _result()

    with pytest.raises(RuntimeError, match="preserve every order"):
        bootstrap.prepare_database(query, "reader-password")

    assert not any("SWAP WITH" in statement for statement in statements)


@pytest.mark.parametrize("phase", ["capacity", "schema"])
def test_setup_retries_have_a_deadline(phase: str, monkeypatch: pytest.MonkeyPatch) -> None:
    elapsed = 0.0
    statements: list[str] = []

    def sleep(seconds: float) -> None:
        nonlocal elapsed
        elapsed += seconds

    def query(statement: str) -> subprocess.CompletedProcess[bytes]:
        statements.append(statement)
        if phase == "capacity" and statement.startswith("CREATE TABLE"):
            return subprocess.CompletedProcess([], 1, stdout=b"", stderr=b"no available capacity")
        if statement.startswith("SHOW COLUMNS"):
            return _result(b"order_id\tbigint\n")
        return _result()

    monkeypatch.setattr(bootstrap, "monotonic", lambda: elapsed)
    monkeypatch.setattr(bootstrap, "sleep", sleep)

    message = "no available capacity" if phase == "capacity" else "schema change did not finish"
    with pytest.raises(RuntimeError, match=message):
        bootstrap.prepare_database(query, "reader-password")

    assert elapsed == 180
    assert not any(statement.startswith("INSERT INTO") for statement in statements)


def _result(output: bytes = b"") -> subprocess.CompletedProcess[bytes]:
    return subprocess.CompletedProcess([], 0, stdout=output, stderr=b"")
