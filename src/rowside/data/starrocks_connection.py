"""StarRocks reader connection and server fingerprint helpers (`connect_starrocks`, `is_starrocks_fingerprint`).

Establishes a PyMySQL connection for one bounded read, verifies the remote
server is StarRocks, pins catalog and database scope, and applies session
dialect, timeout, and memory limits.
"""

import re
import socket
import ssl
from typing import Literal

import pymysql
from pymysql.connections import Connection

from rowside.data.sql_identifiers import starrocks_identifier
from rowside.domain.db_query import DatabaseSourceUnavailableError
from rowside.domain.db_resource import validate_database_connection_overrides

STARROCKS_TIMEOUT_SECONDS = 15
STARROCKS_QUERY_MEMORY_BYTES = 128 * 1024 * 1024
_BUILD_VERSION = re.compile(r"^[0-9]+\.[0-9]+\.[0-9]+-[0-9a-f]{7,40}$")
_RELEASE_VERSION = re.compile(r"^[0-9]+\.[0-9]+\.[0-9]+$")
type StarRocksTransport = Literal["starrocks_demo", "verify_full"]


def connect_starrocks(
    *,
    host: str,
    port: int,
    database: str,
    username: str,
    password: str,
    transport: StarRocksTransport,
    connect_host: str | None = None,
    connect_port: int | None = None,
    ca_cert_path: str | None = None,
) -> Connection:
    """Connect to StarRocks, verify server identity, and configure session read limits.

    Uses `transport="verify_full"` for TLS 1.2+ certificate and hostname
    verification via an explicit `ssl.SSLContext` (loading `ca_cert_path` when
    provided, or system CAs otherwise). Uses `transport="starrocks_demo"` with
    TLS disabled for local demo use. When `connect_host` is provided, dials the
    internal L4 TCP forwarder at `(connect_host, connect_port)` (falling back
    to `port` when `connect_port` is `None`) and passes the socket to PyMySQL
    while keeping `host` for TLS SNI and hostname checks. Connects with
    `utf8mb4`, `autocommit=True`, and short socket timeouts (5s connect/write,
    20s read). Verifies `@@version_comment` and `current_version()` via
    `is_starrocks_fingerprint`, pins `default_catalog` and `database`
    (confirming `catalog()` and `database()`), and sets
    `sql_dialect = 'starrocks'`, `query_timeout = STARROCKS_TIMEOUT_SECONDS`,
    and `query_mem_limit = STARROCKS_QUERY_MEMORY_BYTES`.

    Closes the connection if any post-connect check or session statement fails;
    the caller owns closing the returned connection.

    Raises:
        ValueError: If `ca_cert_path` or `connect_host` is empty, if
            `connect_port` is given without `connect_host`, or if
            `connect_host`, `connect_port`, or `ca_cert_path` is passed outside
            `verify_full`.
        DatabaseSourceUnavailableError: If TCP/TLS connection, StarRocks
            identity verification, catalog/database scoping, or session setup
            fails.
    """
    if ca_cert_path == "":
        raise ValueError("ca_cert_path must not be empty")
    validate_database_connection_overrides(
        transport=transport,
        connect_host=connect_host,
        connect_port=connect_port,
        has_ca_cert=ca_cert_path is not None,
    )
    try:
        connection = _open_starrocks_connection(
            host=host,
            port=port,
            database=database,
            username=username,
            password=password,
            transport=transport,
            connect_host=connect_host,
            connect_port=connect_port,
            ca_cert_path=ca_cert_path,
        )
    except (pymysql.Error, OSError) as error:
        raise DatabaseSourceUnavailableError("Could not connect to StarRocks") from error
    try:
        with connection.cursor() as cursor:
            cursor.execute("SELECT @@version_comment")
            row = cursor.fetchone()
            if row is None or not isinstance(row[0], str):
                raise DatabaseSourceUnavailableError("Configured source is not StarRocks")
            comment = row[0]
            if not (comment.startswith("StarRocks version ") or _BUILD_VERSION.fullmatch(comment)):
                raise DatabaseSourceUnavailableError("Configured source is not StarRocks")
            cursor.execute("SELECT current_version()")
            version_row = cursor.fetchone()
            if version_row is None or not is_starrocks_fingerprint(comment, version_row[0]):
                raise DatabaseSourceUnavailableError("Configured source is not StarRocks")
            cursor.execute("SET CATALOG default_catalog")
            cursor.execute(f"USE {starrocks_identifier(database)}")
            cursor.execute("SELECT catalog(), database()")
            scope = cursor.fetchone()
            if scope is None or scope != ("default_catalog", database):
                raise DatabaseSourceUnavailableError("StarRocks reader scope could not be established")
            cursor.execute("SET sql_dialect = 'starrocks'")
            cursor.execute(f"SET query_timeout = {STARROCKS_TIMEOUT_SECONDS}")
            cursor.execute(f"SET query_mem_limit = {STARROCKS_QUERY_MEMORY_BYTES}")
        return connection
    except (pymysql.Error, DatabaseSourceUnavailableError) as error:
        connection.close()
        if isinstance(error, DatabaseSourceUnavailableError):
            raise
        raise DatabaseSourceUnavailableError("Could not prepare StarRocks reader session") from error


def is_starrocks_fingerprint(comment: object, current: object) -> bool:
    """Return whether `@@version_comment` (`comment`) and `current_version()` (`current`) match StarRocks.

    Accepts two formats when both arguments are strings:
    - a build fingerprint (`<major>.<minor>.<patch>-<7..40 lowercase hex chars>`) equal
      to `current` (for example, `"4.0.1-abcdef0"` and `"4.0.1-abcdef0"`), or
    - a release comment `"StarRocks version <major>.<minor>.<patch>"` where
      `current` equals that version or starts with `"<version> "` (for example,
      `"StarRocks version 4.0.1"` and `"4.0.1 abcdef0"`).
    """
    if not isinstance(comment, str) or not isinstance(current, str):
        return False
    if _BUILD_VERSION.fullmatch(comment):
        return current == comment
    prefix = "StarRocks version "
    if not comment.startswith(prefix):
        return False
    release = comment.removeprefix(prefix)
    return bool(_RELEASE_VERSION.fullmatch(release) and (current == release or current.startswith(release + " ")))


def _open_starrocks_connection(
    *,
    host: str,
    port: int,
    database: str,
    username: str,
    password: str,
    transport: StarRocksTransport,
    connect_host: str | None,
    connect_port: int | None,
    ca_cert_path: str | None,
) -> Connection:
    """Open the PyMySQL connection directly or through an internal TCP forwarder."""
    verify_tls = transport == "verify_full"
    ssl_context = _build_ssl_context(ca_cert_path) if verify_tls else None
    sock = (
        _open_tcp_socket(connect_host, connect_port if connect_port is not None else port, timeout=5)
        if connect_host is not None
        else None
    )
    try:
        connection = pymysql.connect(
            host=host,
            port=port,
            database=database,
            user=username,
            password=password,
            charset="utf8mb4",
            autocommit=True,
            connect_timeout=5,
            read_timeout=20,
            write_timeout=5,
            ssl=ssl_context,
            ssl_disabled=not verify_tls,
            defer_connect=sock is not None,
        )
        if sock is not None:
            connection.connect(sock=sock)
    except BaseException:
        if sock is not None:
            sock.close()
        raise
    return connection


def _build_ssl_context(ca_cert_path: str | None) -> ssl.SSLContext:
    """Build a strict TLS 1.2+ context verifying both certificate chain and hostname."""
    context = ssl.create_default_context(cafile=ca_cert_path)
    context.minimum_version = ssl.TLSVersion.TLSv1_2
    context.verify_mode = ssl.CERT_REQUIRED
    context.check_hostname = True
    return context


def _open_tcp_socket(host: str, port: int, *, timeout: float) -> socket.socket:
    """Dial an internal L4 TCP forwarder with low-latency keepalive options."""
    sock = socket.create_connection((host, port), timeout=timeout)
    try:
        sock.setsockopt(socket.IPPROTO_TCP, socket.TCP_NODELAY, 1)
        sock.setsockopt(socket.SOL_SOCKET, socket.SO_KEEPALIVE, 1)
    except BaseException:
        sock.close()
        raise
    return sock
