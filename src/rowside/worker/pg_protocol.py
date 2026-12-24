"""Compatibility re-exports of the shared database protocol types under `Pg*` aliases."""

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
