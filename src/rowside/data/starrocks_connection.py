"""Connect to StarRocks for a single bounded read."""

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
    """Check the server identity, then set session read limits.

    Raises:
        DatabaseSourceUnavailableError: If TLS, identity, or session setup fails.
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
    """Accept the server only when its version comment matches current_version()."""
    if not isinstance(comment, str) or not isinstance(current, str):
        return False
    if _BUILD_VERSION.fullmatch(comment):
        return current == comment
    prefix = "StarRocks version "
    if not comment.startswith(prefix):
        return False
    release = comment.removeprefix(prefix)
    return bool(_RELEASE_VERSION.fullmatch(release) and (current == release or current.startswith(release + " ")))
