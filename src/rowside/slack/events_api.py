"""FastAPI router adapter (`create_slack_events_router`) for Slack's Events API.

Enforces `MAX_SLACK_EVENT_BYTES` (64 KiB) before forwarding raw signed request
bytes to a Bolt `AsyncApp` on `POST /slack/events`.
"""

import logging

from fastapi import APIRouter, HTTPException, Request, Response
from slack_bolt.adapter.starlette.async_handler import to_async_bolt_request, to_starlette_response
from slack_bolt.async_app import AsyncApp
from slack_bolt.error import BoltError

MAX_SLACK_EVENT_BYTES = 64 * 1024  # Bound one incoming Work Object event to 64 KiB.
_LOGGER = logging.getLogger(__name__)


def create_slack_events_router(bolt_app: AsyncApp) -> APIRouter:
    """Build an `APIRouter` exposing `POST /slack/events` backed by `bolt_app`.

    Reads the raw request stream up to `MAX_SLACK_EVENT_BYTES` (`413` if
    exceeded) and rejects malformed Bolt request payloads with `400`. Maps Bolt
    `404` responses for unhandled events to empty `200` so Slack does not retry
    them, and sets `Cache-Control: no-store` on all Bolt-dispatched responses.
    """
    router = APIRouter()

    @router.post("/slack/events")
    async def receive_event(request: Request) -> Response:
        """Pass the raw signed body to Bolt after enforcing the request limit."""
        body = await _bounded_body(request)
        try:
            bolt_request = to_async_bolt_request(request, body)
        except (BoltError, UnicodeError, ValueError) as error:
            raise HTTPException(status_code=400, detail="Invalid Slack event") from error
        result = await bolt_app.async_dispatch(bolt_request)
        if result.status >= 400:
            _LOGGER.warning("slack_event_delivery rejected status=%s", result.status)
        else:
            _LOGGER.info("slack_event_delivery acknowledged status=%s", result.status)
        if result.status == 404:
            return Response(status_code=200, headers={"Cache-Control": "no-store"})
        response = to_starlette_response(result)
        response.headers["Cache-Control"] = "no-store"
        return response

    return router


async def _bounded_body(request: Request) -> bytes:
    """Stop reading once a Slack event exceeds the local request limit."""
    body = bytearray()
    async for chunk in request.stream():
        if len(body) + len(chunk) > MAX_SLACK_EVENT_BYTES:
            raise HTTPException(status_code=413, detail="Slack event is too large")
        body.extend(chunk)
    return bytes(body)
