"""StarRocks reader connection and server fingerprint helpers (`connect_starrocks`, `is_starrocks_fingerprint`).

Establishes a PyMySQL connection for one bounded read, verifies the remote
server is StarRocks, pins catalog and database scope, and applies session
dialect, timeout, and memory limits.
"""

import re
from typing import Literal

import pymysql
from pymysql.connections import Connection

from rowside.data.sql_identifiers import starrocks_identifier
from rowside.domain.db_query import DatabaseSourceUnavailableError

STARROCKS_TIMEOUT_SECONDS = 15
STARROCKS_QUERY_MEMORY_BYTES = 128 * 1024 * 1024
_BUILD_VERSION = re.compile(r"^[0-9]+\.[0-9]+\.[0-9]+-[0-9a-f]{7,40}$")
_RELEASE_VERSION = re.compile(r"^[0-9]+\.[0-9]+\.[0-9]+$")


def connect_starrocks(
    *,
    host: str,
    port: int,
    database: str,
    username: str,
    password: str,
    transport: Literal["starrocks_demo", "verify_full"],
) -> Connection:
    """Connect to StarRocks, verify server identity, and configure session read limits.

    Uses `transport="verify_full"` for full TLS certificate and hostname
    verification, or `transport="starrocks_demo"` with TLS disabled for local
    demo use. Connects with `utf8mb4`, `autocommit=True`, and short socket
    timeouts (5s connect/write, 20s read). Verifies `@@version_comment` and
    `current_version()` via `is_starrocks_fingerprint`, pins `default_catalog`
    and `database` (confirming `catalog()` and `database()`), and sets
    `sql_dialect = 'starrocks'`, `query_timeout = STARROCKS_TIMEOUT_SECONDS`,
    and `query_mem_limit = STARROCKS_QUERY_MEMORY_BYTES`.

    Closes the connection if any post-connect check or session statement fails;
    the caller owns closing the returned connection.

    Raises:
        DatabaseSourceUnavailableError: If TCP/TLS connection, StarRocks
            identity verification, catalog/database scoping, or session setup
            fails.
    """
    verify_tls = transport == "verify_full"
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
            ssl_disabled=not verify_tls,
            ssl_verify_cert=verify_tls,
            ssl_verify_identity=verify_tls,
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
