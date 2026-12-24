"""Line-delimited stdin/stdout loop and response writer for database worker containers.

Provides `serve_database_requests`, `parse_database_message`, and
`write_database_response` for both PostgreSQL and StarRocks worker engines.
"""

import json
import sys
from threading import Lock
from typing import Protocol

from rowside.worker.db_protocol import DatabaseWorkerCancel, DatabaseWorkerRequest, DatabaseWorkerResponse


class _DatabaseRequestHandler(Protocol):
    """Accept validated commands after engine-specific startup."""

    def submit(self, request: DatabaseWorkerRequest) -> None:
        """Queue a validated operation."""
        ...

    def cancel(self, request_id: str) -> None:
        """Cancel the named operation."""
        ...

    def close(self) -> None:
        """Drain and release engine-owned resources."""
        ...


def serve_database_requests(engine: _DatabaseRequestHandler) -> None:
    """Emit `READY`, dispatch stdin commands until EOF, and always close `engine`.

    Expects the caller to have completed startup validation and any connection
    probe first. Skips lines where parsing or dispatch raises `ValueError`
    (invalid JSON, non-object payloads, or failed Pydantic validation); any
    other exception closes `engine` and propagates.
    """
    sys.stdout.write("READY\n")
    sys.stdout.flush()
    try:
        for line in sys.stdin:
            try:
                message = parse_database_message(line)
                if isinstance(message, DatabaseWorkerCancel):
                    engine.cancel(message.cancel_request_id)
                else:
                    engine.submit(message)
            except ValueError:
                continue
    finally:
        engine.close()


def parse_database_message(line: str) -> DatabaseWorkerRequest | DatabaseWorkerCancel:
    """Decode one JSON object line into a `DatabaseWorkerCancel` or `DatabaseWorkerRequest`.

    Objects containing `"cancel_request_id"` parse as `DatabaseWorkerCancel`;
    all other JSON objects parse as `DatabaseWorkerRequest`.

    Raises:
        ValueError: If `line` is invalid JSON, not a JSON object, or fails
            Pydantic validation.
    """
    message = json.loads(line)
    if not isinstance(message, dict):
        raise ValueError("Database worker command must be an object")
    if "cancel_request_id" in message:
        return DatabaseWorkerCancel.model_validate(message)
    return DatabaseWorkerRequest.model_validate(message)


def write_database_response(response: DatabaseWorkerResponse, *, max_bytes: int, output_lock: Lock) -> None:
    """Serialize and flush one response line under `output_lock`, replacing oversized payloads.

    If the UTF-8 JSON exceeds `max_bytes`, writes
    `DatabaseWorkerResponse(request_id=..., error="result_too_large")` instead.
    """
    payload = response.model_dump_json()
    if len(payload.encode("utf-8")) > max_bytes:
        payload = DatabaseWorkerResponse(request_id=response.request_id, error="result_too_large").model_dump_json()
    with output_lock:
        sys.stdout.write(payload + "\n")
        sys.stdout.flush()
