"""Check the StarRocks fingerprint, TLS verification, and forwarder connection settings."""

import socket
import ssl
import struct
import threading
from pathlib import Path
from typing import Any

import pytest
from pymysql.constants import CLIENT, ER, SERVER_STATUS

from rowside.data.starrocks_connection import connect_starrocks, is_starrocks_fingerprint
from rowside.domain.db_query import DatabaseSourceUnavailableError
from tests.factories.tls import write_self_signed_cert

_MYSQL_PROTOCOL_VERSION = 10
_MYSQL_UTF8MB4_CHARSET_ID = 45
_MYSQL_ERR_PACKET_HEADER = b"\xff"


class _Cursor:
    def __init__(self, fingerprint: object, current: object | None = None) -> None:
        self.fingerprint = fingerprint
        self.current = current
        self.statements: list[str] = []

    def __enter__(self) -> "_Cursor":
        return self

    def __exit__(self, *_args: object) -> None:
        pass

    def execute(self, sql: str) -> None:
        self.statements.append(sql)

    def fetchone(self) -> tuple[object, ...]:
        if self.statements[-1] == "SELECT catalog(), database()":
            return ("default_catalog", "rowside_demo")
        return (self.current if self.statements[-1] == "SELECT current_version()" else self.fingerprint,)


class _Connection:
    def __init__(self, fingerprint: object, current: object | None = None) -> None:
        self.cursor_value = _Cursor(fingerprint, current)
        self.closed = False

    def cursor(self) -> _Cursor:
        return self.cursor_value

    def close(self) -> None:
        self.closed = True


@pytest.mark.parametrize("transport", ["verify_full", "starrocks_demo"])
def test_connection_checks_identity_and_sets_limits(monkeypatch: pytest.MonkeyPatch, transport: str) -> None:
    connection = _Connection("4.0.14-7c18dd9", "4.0.14-7c18dd9")
    arguments: dict[str, Any] = {}

    def fake_connect(**kwargs: Any) -> _Connection:
        arguments.update(kwargs)
        return connection

    monkeypatch.setattr("rowside.data.starrocks_connection.pymysql.connect", fake_connect)
    connect_starrocks(**_options(transport))
    assert not connection.closed
    assert arguments["ssl_disabled"] is (transport == "starrocks_demo")
    if transport == "verify_full":
        ssl_context = arguments["ssl"]
        assert isinstance(ssl_context, ssl.SSLContext)
        assert ssl_context.verify_mode == ssl.CERT_REQUIRED
        assert ssl_context.check_hostname is True
        assert ssl_context.minimum_version == ssl.TLSVersion.TLSv1_2
    else:
        assert arguments["ssl"] is None
    assert arguments["charset"] == "utf8mb4"
    assert connection.cursor_value.statements == [
        "SELECT @@version_comment",
        "SELECT current_version()",
        "SET CATALOG default_catalog",
        "USE `rowside_demo`",
        "SELECT catalog(), database()",
        "SET sql_dialect = 'starrocks'",
        "SET query_timeout = 15",
        "SET query_mem_limit = 134217728",
    ]


@pytest.mark.parametrize("fingerprint", ["MySQL Community Server", "MariaDB Server", "8.0.33", None])
def test_connection_rejects_other_servers_without_disclosing_fingerprint(
    monkeypatch: pytest.MonkeyPatch, fingerprint: object
) -> None:
    connection = _Connection(fingerprint)
    monkeypatch.setattr("rowside.data.starrocks_connection.pymysql.connect", lambda **_kwargs: connection)

    with pytest.raises(DatabaseSourceUnavailableError, match="not StarRocks") as raised:
        connect_starrocks(**_options("verify_full"))
    assert connection.closed
    assert str(fingerprint) not in str(raised.value)
    assert connection.cursor_value.statements == ["SELECT @@version_comment"]


@pytest.mark.parametrize(
    ("comment", "current", "expected"),
    [
        ("StarRocks version 2.1.2", "2.1.2 0782ad7", True),
        ("StarRocks version 2.1.2", "2.1.23 0782ad7", False),
        ("4.0.14-7c18dd9", "4.0.14-other", False),
    ],
    ids=["matching-legacy-version", "different-release", "different-build"],
)
def test_starrocks_fingerprint_requires_matching_current_version(comment: str, current: str, expected: bool) -> None:
    assert is_starrocks_fingerprint(comment, current) is expected


def test_starrocks_rejects_invalid_forwarder_and_ca_combinations() -> None:
    with pytest.raises(ValueError, match="connect_port requires connect_host"):
        connect_starrocks(**_options("verify_full"), connect_port=19030)
    with pytest.raises(ValueError, match="connect_host must not be empty"):
        connect_starrocks(**_options("verify_full"), connect_host="")
    with pytest.raises(ValueError, match="ca_cert_path must not be empty"):
        connect_starrocks(**_options("verify_full"), ca_cert_path="")
    with pytest.raises(ValueError, match="verify_full"):
        connect_starrocks(**_options("starrocks_demo"), connect_host="egress-sr")
    with pytest.raises(ValueError, match="verify_full"):
        connect_starrocks(**_options("starrocks_demo"), ca_cert_path="/certs/ca.pem")


def test_starrocks_verify_full_through_forwarder_checks_sni_ca_and_hostname(tmp_path: Path) -> None:
    cert_path, key_path = write_self_signed_cert(tmp_path, "starrocks", "starrocks.example.test")
    other_ca_path, _ = write_self_signed_cert(tmp_path, "other", "other.example.test")
    server_ctx = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
    server_ctx.load_cert_chain(str(cert_path), str(key_path))
    sni_seen: list[str | None] = []
    handshake_completed: list[bool] = []
    server_ctx.sni_callback = lambda _sock, name, _ctx: sni_seen.append(name)

    listener = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    listener.bind(("127.0.0.1", 0))
    forwarder_port = listener.getsockname()[1]
    listener.listen(5)

    def serve() -> None:
        for _ in range(3):
            try:
                conn, _ = listener.accept()
            except OSError:
                return
            completed = False
            try:
                conn.settimeout(3)
                conn.sendall(_mysql_initial_handshake_packet())
                # Read the client's 4-byte header + 32-byte SSLRequest packet.
                header = _recv_exact(conn, 4)
                length = int.from_bytes(header[:3], "little")
                _recv_exact(conn, length)
                with server_ctx.wrap_socket(conn, server_side=True) as tls_sock:
                    # Wait for the client's post-TLS auth packet (if the client rejected the cert, it closes).
                    if tls_sock.recv(1024):
                        completed = True
                        err_body = (
                            _MYSQL_ERR_PACKET_HEADER
                            + struct.pack("<H", ER.ACCESS_DENIED_ERROR)
                            + b"#28000tls_verified_ok"
                        )
                        tls_sock.sendall(len(err_body).to_bytes(3, "little") + b"\x02" + err_body)
            except OSError:
                pass
            finally:
                handshake_completed.append(completed)
                conn.close()

    server_thread = threading.Thread(target=serve, daemon=True)
    server_thread.start()
    try:
        # 1. Valid CA + matching upstream hostname reaches auth after TLS succeeds.
        with pytest.raises(DatabaseSourceUnavailableError, match="Could not connect to StarRocks"):
            connect_starrocks(
                host="starrocks.example.test",
                port=9030,
                connect_host="127.0.0.1",
                connect_port=forwarder_port,
                ca_cert_path=str(cert_path),
                database="rowside_demo",
                username="reader",
                password="secret",
                transport="verify_full",
            )
        # 2. Wrong hostname rejected during TLS handshake (client never sends auth packet).
        with pytest.raises(DatabaseSourceUnavailableError, match="Could not connect to StarRocks"):
            connect_starrocks(
                host="wrong.example.test",
                port=9030,
                connect_host="127.0.0.1",
                connect_port=forwarder_port,
                ca_cert_path=str(cert_path),
                database="rowside_demo",
                username="reader",
                password="secret",
                transport="verify_full",
            )
        # 3. Untrusted CA rejected during TLS handshake (client never sends auth packet).
        with pytest.raises(DatabaseSourceUnavailableError, match="Could not connect to StarRocks"):
            connect_starrocks(
                host="starrocks.example.test",
                port=9030,
                connect_host="127.0.0.1",
                connect_port=forwarder_port,
                ca_cert_path=str(other_ca_path),
                database="rowside_demo",
                username="reader",
                password="secret",
                transport="verify_full",
            )
    finally:
        listener.close()
        server_thread.join(3)

    assert sni_seen == ["starrocks.example.test", "wrong.example.test", "starrocks.example.test"]
    assert handshake_completed == [True, False, False]


def _mysql_initial_handshake_packet() -> bytes:
    capabilities = CLIENT.PROTOCOL_41 | CLIENT.SSL | CLIENT.SECURE_CONNECTION
    payload = (
        bytes([_MYSQL_PROTOCOL_VERSION])
        + b"8.0.0\x00"
        + struct.pack("<I", 1)
        + b"12345678\x00"
        + struct.pack("<H", capabilities)
        + bytes([_MYSQL_UTF8MB4_CHARSET_ID])
        + struct.pack("<H", SERVER_STATUS.SERVER_STATUS_AUTOCOMMIT)
        + struct.pack("<H", 0)
        + b"\x00"
        + (b"\x00" * 10)
    )
    return len(payload).to_bytes(3, "little") + b"\x00" + payload


def _recv_exact(sock: socket.socket, count: int) -> bytes:
    buffer = bytearray()
    while len(buffer) < count:
        chunk = sock.recv(count - len(buffer))
        if not chunk:
            raise OSError("unexpected EOF")
        buffer.extend(chunk)
    return bytes(buffer)


def _options(transport: str) -> dict[str, Any]:
    return {
        "host": "starrocks" if transport == "starrocks_demo" else "warehouse.example.com",
        "port": 9030,
        "database": "rowside_demo",
        "username": "reader",
        "password": "secret",
        "transport": transport,
    }
