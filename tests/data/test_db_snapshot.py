"""Check shared database snapshot budgets across viewers and sessions."""

from contextlib import ExitStack

import pytest

from rowside.data.db_snapshot import DatabaseSnapshotStore
from rowside.domain.query_errors import SqlSnapshotTooLargeError, UnknownSqlSnapshotError
from rowside.domain.schema import Column


def test_viewer_limit_applies_across_sessions_without_evicting_other_viewers() -> None:
    store = DatabaseSnapshotStore()
    ids = {name: f"{index:032x}" for index, name in enumerate(("other", "a1", "a2", "a3"), start=1)}
    try:
        for name, owner, viewer_key in (
            ("other", "session-b", "team:user-b"),
            ("a1", "session-a1", "team:user-a"),
            ("a2", "session-a2", "team:user-a"),
            ("a3", "session-a3", "team:user-a"),
        ):
            result_id = ids[name]
            store.publish(
                owner=owner,
                viewer_key=viewer_key,
                resource_id="demo",
                result_id=result_id,
                columns=(Column(name="value", data_type="INTEGER"),),
                table_name=f"spv_result_{result_id}",
                order_column=f"spv_order_{result_id}",
                connection=store.new_connection(result_id),
                size_bytes=1,
            )
        with store.acquire("session-b", "demo", ids["other"]):
            pass
        with pytest.raises(UnknownSqlSnapshotError):
            with store.acquire("session-a1", "demo", ids["a1"]):
                pass
        with store.acquire("session-a3", "demo", ids["a3"]):
            pass
    finally:
        store.close()


def test_rejected_admission_preserves_existing_snapshots() -> None:
    store = DatabaseSnapshotStore()
    new_connection = store.new_connection("new")
    records = [("old1", "viewer-a", 1), ("old2", "viewer-a", 1)]
    records.extend((f"busy-{index}", f"viewer-{index}", 15) for index in range(4))
    try:
        for result_id, viewer_key, size_mib in records:
            store.publish(
                owner=viewer_key,
                viewer_key=viewer_key,
                resource_id="demo",
                result_id=result_id,
                columns=(Column(name="value", data_type="INTEGER"),),
                table_name="result",
                order_column="row_number",
                connection=store.new_connection(result_id),
                size_bytes=size_mib * 1024 * 1024,
            )
        with ExitStack() as active:
            for result_id, viewer_key, _ in records[2:]:
                active.enter_context(store.acquire(viewer_key, "demo", result_id))
            with pytest.raises(SqlSnapshotTooLargeError, match="slots are currently in use"):
                store.publish(
                    owner="viewer-a",
                    viewer_key="viewer-a",
                    resource_id="demo",
                    result_id="new",
                    columns=(Column(name="value", data_type="INTEGER"),),
                    table_name="result",
                    order_column="row_number",
                    connection=new_connection,
                    size_bytes=16 * 1024 * 1024,
                )
            for result_id in ("old1", "old2"):
                with store.acquire("viewer-a", "demo", result_id) as (_snapshot, local):
                    assert local.execute("SELECT 1").fetchone() == (1,)
            with pytest.raises(UnknownSqlSnapshotError):
                with store.acquire("viewer-a", "demo", "new"):
                    pass
    finally:
        new_connection.close()
        store.close()
