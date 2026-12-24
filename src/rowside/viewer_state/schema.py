"""DuckDB schema setup and migration (`initialize_schema`) for `viewer.duckdb`.

`ViewerStateStore` calls this once when opening the database. Handles fresh v2
tables, v1-to-v2 private-name deduplication, and marking interrupted share
posts as `'unknown'` after a crash or restart.
"""

from collections import defaultdict

import duckdb

from rowside.domain.saved_view import MAX_VIEW_NAME_CHARACTERS, normalize_view_name
from rowside.viewer_state.transactions import metadata_transaction


def initialize_schema(connection: duckdb.DuckDBPyConnection) -> None:
    """Create or migrate `viewer.duckdb` to schema v2 in one transaction.

    Ensures `state_schema`, `preferences`, `saved_views`, `shared_views`, and
    `view_publications` exist along with the `shared_view_identity` unique
    index on `(team_id, id)`.

    - Empty `state_schema`: creates fresh v2 tables.
    - Version 1: rebuilds `saved_views` with unique `normalized_name` values,
      appending `" (2)"`, `" (3)"`, ... to colliding legacy names instead of
      dropping saved views.
    - Version 2: leaves existing tables alone.

    On every startup, marks `view_publications` rows in `'posting'` and
    `shared_views` rows in `'pending'` as `'unknown'`, because the previous
    process exited before confirming whether Slack accepted the post.

    Args:
        connection: Writable DuckDB connection owned and locked by the caller.

    Raises:
        ValueError: If `state_schema` has an unrecognized version or multiple
            rows.
    """
    with metadata_transaction(connection):
        connection.execute("CREATE TABLE IF NOT EXISTS state_schema (version INTEGER NOT NULL)")
        versions = connection.execute("SELECT version FROM state_schema").fetchall()
        if versions not in ([], [(1,)], [(2,)]):
            raise ValueError("Unsupported viewer state schema version")
        connection.execute(
            "CREATE TABLE IF NOT EXISTS preferences (team_id VARCHAR, user_id VARCHAR, theme VARCHAR NOT NULL, "
            "revision BIGINT NOT NULL, PRIMARY KEY (team_id, user_id))"
        )
        if versions == [(1,)]:
            _migrate_private_names(connection)
        elif not versions:
            _create_private_table(connection)
        connection.execute(
            "CREATE TABLE IF NOT EXISTS shared_views (team_id VARCHAR, file_id VARCHAR, id VARCHAR, name VARCHAR, "
            "normalized_name VARCHAR, definition VARCHAR, source VARCHAR NOT NULL, revision BIGINT NOT NULL, "
            "creator VARCHAR NOT NULL, last_editor VARCHAR NOT NULL, state VARCHAR NOT NULL, "
            "message VARCHAR, PRIMARY KEY (team_id, file_id, id), UNIQUE(team_id, file_id, normalized_name))"
        )
        connection.execute(
            "CREATE TABLE IF NOT EXISTS view_publications (team_id VARCHAR, user_id VARCHAR, operation_id VARCHAR, "
            "file_id VARCHAR NOT NULL, request VARCHAR NOT NULL, view_id VARCHAR NOT NULL, "
            "destination VARCHAR NOT NULL, status VARCHAR NOT NULL, "
            "PRIMARY KEY (team_id, user_id, operation_id))"
        )
        connection.execute("CREATE UNIQUE INDEX IF NOT EXISTS shared_view_identity ON shared_views(team_id, id)")
        connection.execute("UPDATE view_publications SET status = 'unknown' WHERE status = 'posting'")
        connection.execute("UPDATE shared_views SET state = 'unknown' WHERE state = 'pending'")
        connection.execute("DELETE FROM state_schema")
        connection.execute("INSERT INTO state_schema VALUES (2)")


def _create_private_table(connection: duckdb.DuckDBPyConnection) -> None:
    connection.execute(
        "CREATE TABLE saved_views (team_id VARCHAR, user_id VARCHAR, file_id VARCHAR, id VARCHAR, "
        "name VARCHAR NOT NULL, definition VARCHAR NOT NULL, revision BIGINT NOT NULL, "
        "normalized_name VARCHAR NOT NULL, "
        "PRIMARY KEY (team_id, user_id, file_id, id), UNIQUE (team_id, user_id, file_id, normalized_name))"
    )


def _migrate_private_names(connection: duckdb.DuckDBPyConnection) -> None:
    rows = connection.execute(
        "SELECT team_id, user_id, file_id, id, name, definition, revision FROM saved_views "
        "ORDER BY team_id, user_id, file_id, id"
    ).fetchall()
    # Pre-seed existing base names so generated " (2)" suffixes do not collide with later rows.
    reserved: dict[tuple[str, str, str], set[str]] = defaultdict(set)
    used: dict[tuple[str, str, str], set[str]] = defaultdict(set)
    for team, user, file_id, _view_id, name, _definition, _revision in rows:
        reserved[team, user, file_id].add(normalize_view_name(_legacy_name(name)))
    connection.execute("ALTER TABLE saved_views RENAME TO saved_views_v1")
    _create_private_table(connection)
    for team, user, file_id, view_id, name, definition, revision in rows:
        owner = (team, user, file_id)
        base = _legacy_name(name)
        display = base
        key = normalize_view_name(display)
        if key in used[owner]:
            suffix = 2
            while True:
                ending = f" ({suffix})"
                display = base[: MAX_VIEW_NAME_CHARACTERS - len(ending)] + ending
                key = normalize_view_name(display)
                if key not in reserved[owner] and key not in used[owner]:
                    break
                suffix += 1
        used[owner].add(key)
        connection.execute(
            "INSERT INTO saved_views VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
            [team, user, file_id, view_id, display, definition, revision, key],
        )
    connection.execute("DROP TABLE saved_views_v1")


def _legacy_name(name: str) -> str:
    return name.strip()[:MAX_VIEW_NAME_CHARACTERS] or "Untitled View"
