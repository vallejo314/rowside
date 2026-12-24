"""Authenticated loopback HTTP transport and token validation for supervisor clients.

Shared by `SupervisorHttpClient` (file workers) and `DatabaseSupervisorClient`
(database workers) through `SupervisorTransport`, `SupervisorResponse`,
`require_supervisor_token`, `require_supervisor_url`, and
`TRANSPORT_MARGIN_SECONDS` (30s) to enforce loopback origins, total wall-clock
deadlines, and streamed response byte caps.
"""

import asyncio
from dataclasses import dataclass
from urllib.parse import urlsplit

import httpx2
from pydantic import BaseModel

from rowside.worker.errors import WorkerOutputTooLargeError, WorkerProcessError, WorkerTimeoutError

TRANSPORT_MARGIN_SECONDS = 30


@dataclass(frozen=True)
class SupervisorResponse:
    """Carry the HTTP status and bounded response bytes to a supervisor client."""

    status_code: int
    body: bytes


class SupervisorTransport:
    """Loopback `httpx2.AsyncClient` wrapper enforcing total deadlines and byte caps.

    Validates `api_token` via `require_supervisor_token` and requires
    `base_url` to be a plain `http://` loopback origin (`127.0.0.1`,
    `localhost`, or `::1`) with an explicit port and no non-root path, query,
    fragment, or credentials (`ValueError` otherwise). Disables environment
    proxies (`trust_env=False`) and redirects (`follow_redirects=False`).
    """

    def __init__(self, base_url: str, *, api_token: str, transport: httpx2.AsyncBaseTransport | None = None) -> None:
        """Validate `api_token` and loopback `base_url`, then open the HTTP pool."""
        require_supervisor_token(api_token)
        require_supervisor_url(base_url)
        self._client = httpx2.AsyncClient(
            base_url=base_url,
            headers={"Authorization": f"Bearer {api_token}"},
            transport=transport,
            trust_env=False,
            follow_redirects=False,
        )

    async def send(
        self,
        method: str,
        path: str,
        *,
        timeout_seconds: float,
        max_response_bytes: int,
        payload: BaseModel | None = None,
        params: dict[str, str] | None = None,
    ) -> SupervisorResponse:
        """Send one authenticated request and stream its response within `max_response_bytes`.

        Applies one outer `asyncio.timeout(timeout_seconds)` across connection
        acquisition, request write, and full body read so slow trickling chunks
        cannot extend the deadline. Returns status and body bytes without
        interpreting HTTP error codes.

        Raises:
            WorkerOutputTooLargeError: If streamed bytes exceed
                `max_response_bytes`.
            WorkerTimeoutError: On total timeout or `httpx2.TimeoutException`.
            WorkerProcessError: On `httpx2.RequestError` transport failures.
        """
        try:
            async with asyncio.timeout(timeout_seconds):
                async with self._client.stream(
                    method,
                    path,
                    json=payload.model_dump(mode="json") if payload is not None else None,
                    params=params,
                    timeout=timeout_seconds,
                ) as response:
                    body = bytearray()
                    async for chunk in response.aiter_bytes():
                        if len(body) + len(chunk) > max_response_bytes:
                            raise WorkerOutputTooLargeError("Supervisor response exceeds the byte limit")
                        body.extend(chunk)
                    return SupervisorResponse(status_code=response.status_code, body=bytes(body))
        except (TimeoutError, httpx2.TimeoutException) as error:
            raise WorkerTimeoutError("Supervisor request timed out") from error
        except httpx2.RequestError as error:
            raise WorkerProcessError("Could not contact worker supervisor") from error

    async def aclose(self) -> None:
        """Close the owned HTTP connection pool."""
        await self._client.aclose()


def require_supervisor_token(api_token: str) -> None:
    """Require `api_token` to be at least 32 characters, all visible ASCII (codes 33-126), or raise `ValueError`."""
    if len(api_token) < 32 or not api_token.isascii() or any(not 33 <= ord(char) <= 126 for char in api_token):
        raise ValueError("Supervisor API token must contain at least 32 visible ASCII characters")


def require_supervisor_url(base_url: str) -> None:
    """Require `base_url` to be a plain loopback `http://` origin with an explicit port, or raise `ValueError`."""
    try:
        parts = urlsplit(base_url)
        valid = (
            parts.scheme == "http"
            and parts.hostname in ("127.0.0.1", "localhost", "::1")
            and parts.port is not None
            and parts.path in ("", "/")
            and not parts.query
            and not parts.fragment
            and parts.username is None
            and parts.password is None
        )
    except ValueError:
        raise ValueError("Supervisor URL must be a plain loopback HTTP origin") from None
    if not valid:
        raise ValueError("Supervisor URL must be a plain loopback HTTP origin")
