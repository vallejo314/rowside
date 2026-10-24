"""Preserve PostgreSQL worker imports through the shared database protocol."""

from rowside.worker.db_protocol import (
    DatabaseOperation,
    DatabaseWorkerCancel,
    DatabaseWorkerRequest,
    DatabaseWorkerResponse,
    DatabaseWorkerStart,
)

PgOperation = DatabaseOperation
PgWorkerCancel = DatabaseWorkerCancel
PgWorkerRequest = DatabaseWorkerRequest
PgWorkerResponse = DatabaseWorkerResponse
PgWorkerStart = DatabaseWorkerStart
