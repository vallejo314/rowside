"""Check admission across logical viewers and PostgreSQL TLS/forwarder wiring."""

import socket
import ssl
import struct
import threading
from collections import Counter
from pathlib import Path
from threading import Lock
from time import monotonic, sleep

import psycopg
import pytest
from pydantic import SecretStr

from rowside.data.db_snapshot import DatabaseSnapshotStore
from rowside.domain.db_query import DatabaseCatalog
from rowside.worker.db_protocol import DatabaseWorkerRequest, DatabaseWorkerResponse, DatabaseWorkerStart
from rowside.worker.pg_engine import PgWorkerEngine, _pg_pool_kwargs
from tests.factories.tls import write_self_signed_cert

_PG_SSL_REQUEST_CODE = 80877103
_PG_SSL_REQUEST = struct.pack("!II", 8, _PG_SSL_REQUEST_CODE)
_PG_ERROR_RESPONSE_TAG = b"E"
_PG_AUTH_SQLSTATE = (psycopg.errors.InvalidAuthorizationSpecification.sqlstate or "28000").encode("ascii")


def test_twenty_viewers_share_three_jobs(monkeypatch: pytest.MonkeyPatch) -> None:
    start = DatabaseWorkerStart(
        resource_id="integration",
        host="127.0.0.1",
        port=1,
        database="unused",
        username="unused",
        password=SecretStr("unused"),
        transport="verify_full",
        pool_max=3,
    )
    engine = PgWorkerEngine(start, DatabaseSnapshotStore(export_directory=Path(".")))
    lock = Lock()
    active = 0
    peak = 0
    replies: list[DatabaseWorkerResponse] = []

    def operation(_request: DatabaseWorkerRequest) -> DatabaseCatalog:
        nonlocal active, peak
        with lock:
            active += 1
            peak = max(peak, active)
        sleep(0.01)
        with lock:
            active -= 1
        return DatabaseCatalog(database_name="demo", columns=())

    monkeypatch.setattr(engine, "_operation", operation)
    monkeypatch.setattr(engine, "_write", replies.append)
    for n in range(20):
        engine.submit(
            DatabaseWorkerRequest(
                request_id=f"{n:032x}", owner=f"session-{n}", viewer_key=f"viewer-{n}", operation="metadata"
            )
        )
    deadline = monotonic() + 3
    while len(replies) < 20 and monotonic() < deadline:
        sleep(0.01)
    engine.close()
    assert peak == 3
    assert Counter(reply.request_id for reply in replies) == Counter(f"{n:032x}" for n in range(20))
    assert all(reply.error is None for reply in replies)


def test_pg_pool_kwargs_configure_sslrootcert_and_forwarder_hostaddr(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    local = _pg_pool_kwargs(
        DatabaseWorkerStart(
            resource_id="local-pg",
            host="db",
            port=5432,
            database="demo",
            username="reader",
            password=SecretStr("secret"),
            transport="isolated_local",
        )
    )
    assert isinstance(local, dict)
    assert local["sslmode"] == "disable"
    assert "sslrootcert" not in local
    assert "hostaddr" not in local

    direct_tls = _pg_pool_kwargs(
        DatabaseWorkerStart(
            resource_id="direct-pg",
            host="db.example.com",
            port=5432,
            database="demo",
            username="reader",
            password=SecretStr("secret"),
            transport="verify_full",
        )
    )
    assert isinstance(direct_tls, dict)
    assert direct_tls["sslmode"] == "verify-full"
    expected_ca = ssl.get_default_verify_paths().cafile
    assert direct_tls["sslrootcert"] == (expected_ca if expected_ca and Path(expected_ca).is_file() else "system")
    assert "hostaddr" not in direct_tls

    missing_ca = str(tmp_path / "missing-ca.pem")
    monkeypatch.setattr(
        "rowside.worker.pg_engine.ssl.get_default_verify_paths",
        lambda: ssl.DefaultVerifyPaths(missing_ca, "", "SSL_CERT_FILE", missing_ca, "SSL_CERT_DIR", ""),
    )
    fallback_tls = _pg_pool_kwargs(
        DatabaseWorkerStart(
            resource_id="direct-pg",
            host="db.example.com",
            port=5432,
            database="demo",
            username="reader",
            password=SecretStr("secret"),
            transport="verify_full",
        )
    )
    assert isinstance(fallback_tls, dict)
    assert fallback_tls["sslrootcert"] == "system"

    proxied = _pg_pool_kwargs(
        DatabaseWorkerStart(
            resource_id="proxied-pg",
            host="db.corp.example.com",
            port=25060,
            connect_host="egress-prod-pg",
            connect_port=15432,
            ca_cert_path="/certs/ca.pem",
            database="analytics",
            username="reader",
            password=SecretStr("secret"),
            transport="verify_full",
        )
    )
    assert callable(proxied)
    monkeypatch.setattr(
        "rowside.worker.pg_engine.socket.getaddrinfo",
        lambda host, port, *_args: [(socket.AF_INET, socket.SOCK_STREAM, socket.IPPROTO_TCP, "", ("172.28.0.9", port))],
    )
    resolved = proxied()
    assert resolved["host"] == "db.corp.example.com"
    assert resolved["hostaddr"] == "172.28.0.9"
    assert resolved["port"] == 15432
    assert resolved["sslmode"] == "verify-full"
    assert resolved["sslrootcert"] == "/certs/ca.pem"

    def fail_dns(*_args: object) -> list[object]:
        raise socket.gaierror("resolution failed")

    monkeypatch.setattr("rowside.worker.pg_engine.socket.getaddrinfo", fail_dns)
    with pytest.raises(psycopg.OperationalError, match="resolve database forwarder"):
        proxied()


def test_pg_verify_full_through_forwarder_checks_sni_ca_and_hostname(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    cert_path, key_path = write_self_signed_cert(tmp_path, "upstream", "upstream.example.test")
    other_ca_path, _ = write_self_signed_cert(tmp_path, "other", "other.example.test")
    server_ctx = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
    server_ctx.load_cert_chain(str(cert_path), str(key_path))
    sni_seen: list[str | None] = []
    verified_auth_attempts = 0
    server_ctx.sni_callback = lambda _sock, name, _ctx: sni_seen.append(name)

    listener = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    listener.bind(("127.0.0.1", 0))
    forwarder_port = listener.getsockname()[1]
    listener.listen(5)

    def serve() -> None:
        nonlocal verified_auth_attempts
        while True:
            try:
                conn, _ = listener.accept()
            except OSError:
                return
            try:
                conn.settimeout(3)
                if conn.recv(len(_PG_SSL_REQUEST)) != _PG_SSL_REQUEST:
                    continue
                conn.sendall(b"S")
                with server_ctx.wrap_socket(conn, server_side=True) as tls_sock:
                    if tls_sock.recv(1024):
                        verified_auth_attempts += 1
                    payload = b"SERROR\x00VFATAL\x00C" + _PG_AUTH_SQLSTATE + b"\x00Mverified_tls_ok\x00\x00"
                    tls_sock.sendall(_PG_ERROR_RESPONSE_TAG + (len(payload) + 4).to_bytes(4, "big") + payload)
            except OSError:
                pass
            finally:
                conn.close()

    server_thread = threading.Thread(target=serve, daemon=True)
    server_thread.start()
    try:
        valid_start = DatabaseWorkerStart(
            resource_id="proxied-pg",
            host="upstream.example.test",
            port=25060,
            connect_host="127.0.0.1",
            connect_port=forwarder_port,
            ca_cert_path=str(cert_path),
            database="analytics",
            username="reader",
            password=SecretStr("secret"),
            transport="verify_full",
            pool_max=1,
        )
        valid_kwargs = _pg_pool_kwargs(valid_start)
        assert callable(valid_kwargs)
        with pytest.raises(psycopg.OperationalError, match="verified_tls_ok"):
            psycopg.connect(**valid_kwargs())

        # Exercise PgWorkerEngine + ConnectionPool callable kwargs end-to-end against the TLS forwarder.
        engine = PgWorkerEngine(valid_start, DatabaseSnapshotStore(export_directory=tmp_path))
        engine._pool.timeout = 0.5
        replies: list[DatabaseWorkerResponse] = []
        monkeypatch.setattr(engine, "_write", replies.append)
        try:
            engine.submit(
                DatabaseWorkerRequest(request_id="a" * 32, owner="owner", viewer_key="viewer", operation="metadata")
            )
            deadline = monotonic() + 3
            while not replies and monotonic() < deadline:
                sleep(0.01)
        finally:
            engine.close()
        assert len(replies) == 1
        assert replies[0].error == "source_unavailable"
        assert verified_auth_attempts >= 2

        wrong_host_kwargs = _pg_pool_kwargs(
            DatabaseWorkerStart(
                resource_id="proxied-pg",
                host="wrong.example.test",
                port=25060,
                connect_host="127.0.0.1",
                connect_port=forwarder_port,
                ca_cert_path=str(cert_path),
                database="analytics",
                username="reader",
                password=SecretStr("secret"),
                transport="verify_full",
            )
        )
        assert callable(wrong_host_kwargs)
        with pytest.raises(psycopg.OperationalError, match="does not match host name"):
            psycopg.connect(**wrong_host_kwargs())

        untrusted_ca_kwargs = _pg_pool_kwargs(
            DatabaseWorkerStart(
                resource_id="proxied-pg",
                host="upstream.example.test",
                port=25060,
                connect_host="127.0.0.1",
                connect_port=forwarder_port,
                ca_cert_path=str(other_ca_path),
                database="analytics",
                username="reader",
                password=SecretStr("secret"),
                transport="verify_full",
            )
        )
        assert callable(untrusted_ca_kwargs)
        with pytest.raises(psycopg.OperationalError, match="certificate verify failed"):
            psycopg.connect(**untrusted_ca_kwargs())
    finally:
        listener.close()
        server_thread.join(3)

    assert sni_seen[:2] == ["upstream.example.test", "upstream.example.test"]
    assert "wrong.example.test" in sni_seen
    assert sni_seen[-1] == "upstream.example.test"
