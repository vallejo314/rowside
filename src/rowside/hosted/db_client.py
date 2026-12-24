"""Loopback HTTP client (`DatabaseSupervisorClient`) for the private database supervisor.

Sends typed `DatabaseWorkerRequest` payloads with a shared bearer token, checks
that responses match the initiating `request_id`, and delivers bounded
cancellation requests when a caller times out or cancels.
"""

import asyncio
import logging

import httpx2
from pydantic import ValidationError

from rowside.domain.worker_limits import WorkerLimits
from rowside.worker.db_protocol import DatabaseWorkerRequest, DatabaseWorkerResponse
from rowside.worker.errors import WorkerProcessError, WorkerTimeoutError
from rowside.worker.supervisor.transport import TRANSPORT_MARGIN_SECONDS, SupervisorTransport

_REQUEST_TIMEOUT_SECONDS = 45
_CANCEL_TIMEOUT_SECONDS = 5
_RESPONSE_HEADROOM_BYTES = 2048
_LOGGER = logging.getLogger(__name__)


class DatabaseSupervisorClient:
    """HTTP client for correlated database worker requests over loopback.

    Caps response bodies at `limits.max_response_bytes + 2048` and uses a
    45-second timeout for normal operations or
    `limits.export_timeout_seconds + TRANSPORT_MARGIN_SECONDS` for `"export"`.
    Call `aclose` on shutdown to release the underlying HTTP pool.
    """

    def __init__(
        self,
        base_url: str,
        *,
        api_token: str,
        limits: WorkerLimits | None = None,
        transport: httpx2.AsyncBaseTransport | None = None,
    ) -> None:
        """Create a loopback transport authenticated with `api_token`.

        Raises `ValueError` if `base_url` is not a plain loopback HTTP origin
        or `api_token` is shorter than 32 visible ASCII characters.
        """
        self._limits = limits if limits is not None else WorkerLimits()
        self._max_response_bytes = self._limits.max_response_bytes + _RESPONSE_HEADROOM_BYTES
        self._transport = SupervisorTransport(base_url, api_token=api_token, transport=transport)

    async def execute(self, resource_id: str, request: DatabaseWorkerRequest) -> DatabaseWorkerResponse:
        """Send one database operation and verify its `request_id` in the reply.

        On caller `CancelledError` or a transport timeout (`WorkerTimeoutError`),
        sends a best-effort 5-second `DELETE` cancellation to the supervisor
        (shielded from repeated caller cancellation) before re-raising the
        original error. An HTTP 504 from the supervisor raises
        `WorkerTimeoutError` directly without sending a `DELETE` request.

        Raises:
            WorkerTimeoutError: On transport timeout or HTTP 504 from the
                supervisor.
            WorkerProcessError: On transport errors, oversized responses
                (`WorkerOutputTooLargeError`), other non-200 status codes,
                invalid response JSON, or a mismatched `request_id`.
        """
        try:
            response = await self._transport.send(
                "POST",
                f"/internal/database/{resource_id}/execute",
                payload=request,
                timeout_seconds=(
                    self._limits.export_timeout_seconds + TRANSPORT_MARGIN_SECONDS
                    if request.operation == "export"
                    else _REQUEST_TIMEOUT_SECONDS
                ),
                max_response_bytes=self._max_response_bytes,
            )
        except (asyncio.CancelledError, WorkerTimeoutError):
            await self._cancel_interrupted(resource_id, request.request_id)
            raise
        if response.status_code == 504:
            raise WorkerTimeoutError("Database supervisor timed out")
        if response.status_code != 200:
            raise WorkerProcessError("Database supervisor could not complete the request")
        return _parse_response(response.body, request_id=request.request_id)

    async def aclose(self) -> None:
        """Close the private HTTP pool when the hosted app stops."""
        await self._transport.aclose()

    async def _cancel_interrupted(self, resource_id: str, request_id: str) -> None:
        """Finish one bounded cancel attempt despite repeated caller cancellation."""
        task = asyncio.create_task(self._send_cancel(resource_id, request_id))
        while not task.done():
            try:
                await asyncio.shield(task)
            except asyncio.CancelledError:
                continue
        task.result()

    async def _send_cancel(self, resource_id: str, request_id: str) -> None:
        try:
            response = await self._transport.send(
                "DELETE",
                f"/internal/database/{resource_id}/executions/{request_id}",
                timeout_seconds=_CANCEL_TIMEOUT_SECONDS,
                max_response_bytes=self._max_response_bytes,
            )
            if response.status_code != 204:
                raise WorkerProcessError("Database supervisor rejected cancellation")
        except Exception:
            _LOGGER.warning("Could not deliver database request cancellation", exc_info=True)


def _parse_response(body: bytes, *, request_id: str) -> DatabaseWorkerResponse:
    """Validate response data and require the initiating request ID."""
    try:
        result = DatabaseWorkerResponse.model_validate_json(body)
    except ValidationError:
        raise WorkerProcessError("Database supervisor returned an invalid response") from None
    if result.request_id != request_id:
        raise WorkerProcessError("Database supervisor returned a mismatched response")
    return result
