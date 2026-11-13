"""Keep the old database container imports available."""

from rowside.worker.db_container import DatabaseContainerSession

PgContainerSession = DatabaseContainerSession

__all__ = ["DatabaseContainerSession", "PgContainerSession"]
