"""Read and write the database worker's line-delimited protocol."""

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
    """Announce readiness, then dispatch commands and close the engine on exit.

    Invalid commands are skipped. The engine closes when input ends or a
    handler raises an exception other than ValueError. The caller handles
    startup validation and connection probes.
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
    """Decode one command, requiring an object before inspecting its fields.

    Raises:
        ValueError: If the line is invalid JSON or fails command validation.
    """
    message = json.loads(line)
    if not isinstance(message, dict):
        raise ValueError("Database worker command must be an object")
    if "cancel_request_id" in message:
        return DatabaseWorkerCancel.model_validate(message)
    return DatabaseWorkerRequest.model_validate(message)


def write_database_response(response: DatabaseWorkerResponse, *, max_bytes: int, output_lock: Lock) -> None:
    """Replace oversized payloads, then write and flush the line under the engine's lock."""
    payload = response.model_dump_json()
    if len(payload.encode("utf-8")) > max_bytes:
        payload = DatabaseWorkerResponse(request_id=response.request_id, error="result_too_large").model_dump_json()
    with output_lock:
        sys.stdout.write(payload + "\n")
        sys.stdout.flush()
