import asyncio
from pathlib import Path
from unittest.mock import Mock

import duckdb
import pytest

from rowside.domain.saved_view import SavedSource, SavedViewDefinition, SaveViewRequest, ShareViewRequest
from rowside.domain.viewer_launch import SlackThread, ViewMessage
from rowside.domain.viewer_scope import ViewerScope
from rowside.viewer_state.schema import initialize_schema
from rowside.viewer_state.store import ViewerStateStore


@pytest.mark.parametrize("operation", ["reserve", "retry", "confirm", "fail", "uncertain"])
def test_publication_failure_rolls_back_both_tables_and_allows_retry(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, operation: str
) -> None:
    async def exercise() -> None:
        store = ViewerStateStore(tmp_path)
        scope = ViewerScope(team_id="T1", user_id="U1", file_id="F1")
        thread = SlackThread(channel_id="C1", thread_ts="123.456")
        message = ViewMessage(channel_id="C1", message_ts="123.789")
        try:
            private = await store.save_view(
                scope,
                SaveViewRequest(
                    name="Orders", definition=SavedViewDefinition(source=SavedSource(file_id="F1"), sql="SELECT 1")
                ),
            )
            request = ShareViewRequest(
                private_view_id=private.id, expected_revision=1, name="Orders", operation_id="a" * 32
            )
            if operation != "reserve":
                await store.reserve_share(scope, request, thread)
            if operation == "retry":
                await store.fail_share(scope, request.operation_id, uncertain=False)
            connection = store._connection
            assert connection is not None
            before = _records(connection)
            writes = 0

            def execute(query: str, parameters: list[object] | None = None) -> duckdb.DuckDBPyConnection:
                nonlocal writes
                if query.startswith(("INSERT", "UPDATE")):
                    writes += 1
                    if writes == 2:
                        raise OSError("injected second-write failure")
                return connection.execute(query, parameters)

            async def change() -> None:
                if operation in ("reserve", "retry"):
                    await store.reserve_share(scope, request, thread)
                elif operation == "confirm":
                    await store.finish_share(scope, request.operation_id, message)
                else:
                    await store.fail_share(scope, request.operation_id, uncertain=operation == "uncertain")

            proxy = Mock(spec=duckdb.DuckDBPyConnection)
            proxy.execute.side_effect = execute
            with monkeypatch.context() as patch:
                patch.setattr(store, "_connection", proxy)
                with pytest.raises(OSError, match="second-write"):
                    await change()
            assert writes == 2
            assert _records(connection) == before
            await change()
            after = _records(connection)
            assert after != before
            await store.close()
            with duckdb.connect(str(tmp_path / "viewer.duckdb")) as reopened:
                assert _records(reopened) == after
        finally:
            await store.close()

    asyncio.run(exercise())


def test_failed_migration_restores_version_one_names_and_schema(tmp_path: Path) -> None:
    with duckdb.connect(str(tmp_path / "viewer.duckdb")) as connection:
        connection.execute("CREATE TABLE state_schema(version INTEGER)")
        connection.execute("INSERT INTO state_schema VALUES (1)")
        connection.execute(
            "CREATE TABLE saved_views(team_id VARCHAR, user_id VARCHAR, file_id VARCHAR, id VARCHAR, "
            "name VARCHAR, definition VARCHAR, revision INTEGER)"
        )
        connection.execute("INSERT INTO saved_views VALUES ('T1', 'U1', 'F1', ?, ' Orders ', '{}', 7)", ["a" * 32])
        before = connection.execute("SELECT * FROM saved_views").fetchall()

        def execute(query: str, parameters: list[object] | None = None) -> duckdb.DuckDBPyConnection:
            if query.startswith("CREATE TABLE IF NOT EXISTS shared_views"):
                raise OSError("injected migration failure")
            return connection.execute(query, parameters)

        proxy = Mock(spec=duckdb.DuckDBPyConnection)
        proxy.execute.side_effect = execute
        with pytest.raises(OSError, match="migration failure"):
            initialize_schema(proxy)
        assert connection.execute("SELECT * FROM saved_views").fetchall() == before
        assert connection.execute("SELECT version FROM state_schema").fetchall() == [(1,)]
        assert connection.execute("SHOW TABLES").fetchall() == [("saved_views",), ("state_schema",)]
        initialize_schema(connection)
        assert connection.execute("SELECT name, revision FROM saved_views").fetchall() == [("Orders", 7)]
        assert connection.execute("SELECT version FROM state_schema").fetchall() == [(2,)]


def _records(connection: duckdb.DuckDBPyConnection) -> tuple[list[tuple[object, ...]], list[tuple[object, ...]]]:
    return (
        connection.execute("SELECT * FROM shared_views ORDER BY id").fetchall(),
        connection.execute("SELECT * FROM view_publications ORDER BY operation_id").fetchall(),
    )
