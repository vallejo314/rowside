"""Call the private database supervisor through its loopback API."""

import asyncio
import logging

import httpx2
from pydantic import ValidationError

from rowside.domain.worker_limits import WorkerLimits
from rowside.worker.db_protocol import DatabaseWorkerRequest, DatabaseWorkerResponse
from rowside.worker.errors import WorkerProcessError, WorkerTimeoutError
from rowside.worker.supervisor.transport import SupervisorTransport

_CANCEL_SECONDS = 5
_LOGGER = logging.getLogger(__name__)


class DatabaseSupervisorClient:
    """Transport correlated database operations with a private bearer token."""

    def __init__(
        self,
        base_url: str,
        *,
        api_token: str,
        limits: WorkerLimits | None = None,
        transport: httpx2.AsyncBaseTransport | None = None,
    ) -> None:
        """Require a plain loopback origin for the supervisor connection."""
        self._limits = limits if limits is not None else WorkerLimits()
        self._max_response_bytes = self._limits.max_response_bytes + 2048
        self._transport = SupervisorTransport(base_url, api_token=api_token, transport=transport)

    async def execute(self, resource_id: str, request: DatabaseWorkerRequest) -> DatabaseWorkerResponse:
        """Validate a correlated response and cancel interrupted executions.

        Cancellation delivery is bounded and best effort. It may race request
        admission, and a failed delivery does not replace the caller's timeout
        or cancellation.
        """
        try:
            status, body = await self._transport.send(
                "POST",
                f"/internal/database/{resource_id}/execute",
                payload=request,
                timeout_seconds=self._limits.export_timeout_seconds + 30 if request.operation == "export" else 45,
                max_response_bytes=self._max_response_bytes,
            )
        except (asyncio.CancelledError, WorkerTimeoutError):
            await self._cancel_interrupted(resource_id, request.request_id)
            raise
        if status == 504:
            raise WorkerTimeoutError("Database supervisor timed out")
        if status != 200:
            raise WorkerProcessError("Database supervisor could not complete the request")
        try:
            result = DatabaseWorkerResponse.model_validate_json(body)
        except ValidationError:
            raise WorkerProcessError("Database supervisor returned an invalid response") from None
        if result.request_id != request.request_id:
            raise WorkerProcessError("Database supervisor returned a mismatched response")
        return result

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
            status, _body = await self._transport.send(
                "DELETE",
                f"/internal/database/{resource_id}/executions/{request_id}",
                timeout_seconds=_CANCEL_SECONDS,
                max_response_bytes=self._max_response_bytes,
            )
            if status != 204:
                raise WorkerProcessError("Database supervisor rejected cancellation")
        except Exception:
            _LOGGER.warning("Could not deliver database request cancellation", exc_info=True)
