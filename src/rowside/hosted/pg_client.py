"""Call the private database supervisor through its loopback API."""

from urllib.parse import urlsplit

import httpx2
from pydantic import ValidationError

from rowside.domain.worker_limits import WorkerLimits
from rowside.worker.errors import WorkerProcessError, WorkerTimeoutError
from rowside.worker.pg_protocol import PgWorkerRequest, PgWorkerResponse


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
        if len(api_token) < 32:
            raise ValueError("Supervisor API token must contain at least 32 characters")
        try:
            parsed = urlsplit(base_url)
            port = parsed.port
        except ValueError as error:
            raise ValueError("Supervisor URL must be a plain loopback HTTP origin") from error
        if (
            parsed.scheme != "http"
            or parsed.hostname not in {"127.0.0.1", "localhost", "::1"}
            or port is None
            or parsed.path not in {"", "/"}
            or parsed.query
            or parsed.fragment
            or parsed.username is not None
            or parsed.password is not None
        ):
            raise ValueError("Supervisor URL must be a plain loopback HTTP origin")
        self._limits = limits if limits is not None else WorkerLimits()
        self._max_response_bytes = self._limits.max_response_bytes + 2048
        self._client = httpx2.AsyncClient(
            base_url=base_url,
            headers={"Authorization": f"Bearer {api_token}"},
            timeout=45,
            transport=transport,
            trust_env=False,
        )

    async def execute(self, resource_id: str, request: PgWorkerRequest) -> PgWorkerResponse:
        """Send one operation and validate its correlated response."""
        try:
            timeout = self._limits.export_timeout_seconds + 30 if request.operation == "export" else 45
            async with self._client.stream(
                "POST",
                f"/internal/database/{resource_id}/execute",
                json=request.model_dump(mode="json"),
                timeout=timeout,
            ) as response:
                content = bytearray()
                async for chunk in response.aiter_bytes():
                    content.extend(chunk)
                    if len(content) > self._max_response_bytes:
                        raise WorkerProcessError("Database supervisor response exceeds its limit")
                if response.status_code >= 400:
                    raise WorkerProcessError("Database supervisor could not complete the request")
                try:
                    result = PgWorkerResponse.model_validate_json(bytes(content))
                except ValidationError as error:
                    raise WorkerProcessError("Database supervisor returned an invalid response") from error
                if result.request_id != request.request_id:
                    raise WorkerProcessError("Database supervisor returned a mismatched response")
                return result
        except httpx2.TimeoutException as error:
            raise WorkerTimeoutError("Database supervisor timed out") from error
        except httpx2.RequestError as error:
            raise WorkerProcessError("Database supervisor is unavailable") from error

    async def aclose(self) -> None:
        """Close the private HTTP pool when the hosted app stops."""
        await self._client.aclose()
