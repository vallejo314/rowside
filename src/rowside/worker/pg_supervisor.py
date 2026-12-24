"""Compatibility re-exports of `DatabaseWorkerSupervisor` and `PG_WORKER_IDLE_SECONDS`."""

from rowside.worker.db_supervisor import DATABASE_WORKER_IDLE_SECONDS as PG_WORKER_IDLE_SECONDS
from rowside.worker.db_supervisor import DatabaseWorkerSupervisor

__all__ = ["DatabaseWorkerSupervisor", "PG_WORKER_IDLE_SECONDS"]
