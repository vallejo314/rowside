"""Bound authenticated HTTP exchanges with the local worker supervisor."""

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
    """Own the loopback pool and enforce byte and total-time budgets."""

    def __init__(self, base_url: str, *, api_token: str, transport: httpx2.AsyncBaseTransport | None = None) -> None:
        """Validate the private endpoint before creating its connection pool."""
        require_supervisor_token(api_token)
        _require_loopback_url(base_url)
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
        """Read a bounded response without interpreting operation-specific statuses.

        The total deadline includes connection acquisition, writing, and reading;
        an intermittently progressing response cannot extend it.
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
    """Require a private token that can be sent unchanged in an HTTP header."""
    if len(api_token) < 32 or not api_token.isascii() or any(not 33 <= ord(char) <= 126 for char in api_token):
        raise ValueError("Supervisor API token must contain at least 32 visible ASCII characters")


def _require_loopback_url(base_url: str) -> None:
    """Keep the unencrypted supervisor connection on this host."""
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
