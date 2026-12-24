"""Compatibility re-export of `DatabaseContainerSession` (aliased as `PgContainerSession`)."""

from rowside.worker.db_container import DatabaseContainerSession

PgContainerSession = DatabaseContainerSession

__all__ = ["DatabaseContainerSession", "PgContainerSession"]
