"""Keep the PostgreSQL snapshot import compatible with the shared store."""

from rowside.data.db_snapshot import DatabaseSnapshotStore

PgSnapshotStore = DatabaseSnapshotStore
