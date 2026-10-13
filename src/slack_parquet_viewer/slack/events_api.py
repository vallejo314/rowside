"""Accept signed Slack Events API requests without exposing a viewer file."""

from collections.abc import Awaitable, Callable

from fastapi import APIRouter, BackgroundTasks, HTTPException, Request, Response
from fastapi.responses import PlainTextResponse
from pydantic import BaseModel, Field, ValidationError
from slack_sdk.signature import SignatureVerifier

from slack_parquet_viewer.domain.work_object_open import WorkObjectOpen
from slack_parquet_viewer.slack.work_object_open import (
    InvalidWorkObjectEvent,
    UntrustedSlackRequest,
    parse_verified_work_object_open,
    verify_slack_request,
)

MAX_SLACK_EVENT_BYTES = 64 * 1024  # Bound one incoming Work Object event to 64 KiB.


def create_slack_events_router(
    verifier: SignatureVerifier, on_open: Callable[[WorkObjectOpen], Awaitable[None]]
) -> APIRouter:
    """Verify and acknowledge Slack events before processing Work Object clicks.

    Args:
        verifier: SDK verifier configured with the app signing secret.
        on_open: Async handler that checks file access and presents details.

    Returns:
        A router for Slack's event subscription URL.
    """
    router = APIRouter()

    @router.post("/slack/events")
    async def receive_event(request: Request, background_tasks: BackgroundTasks) -> Response:
        """Answer Slack's challenge or schedule one verified Work Object open."""
        body = await _bounded_body(request)
        try:
            verify_slack_request(body, request.headers, verifier)
        except UntrustedSlackRequest as error:
            raise HTTPException(status_code=401, detail="Invalid Slack signature") from error
        try:
            envelope = _EventEnvelope.model_validate_json(body)
        except ValidationError as error:
            raise HTTPException(status_code=400, detail="Invalid Slack event") from error
        if envelope.type == "url_verification":
            if not envelope.challenge:
                raise HTTPException(status_code=400, detail="Slack challenge is missing")
            return PlainTextResponse(envelope.challenge, headers={"Cache-Control": "no-store"})
        if envelope.type == "event_callback" and envelope.event is not None:
            if envelope.event.type == "entity_details_requested":
                try:
                    opened = parse_verified_work_object_open(body, request.headers, verifier)
                except InvalidWorkObjectEvent as error:
                    raise HTTPException(status_code=400, detail="Invalid Work Object event") from error
                background_tasks.add_task(on_open, opened)
        return Response(status_code=200)

    return router


async def _bounded_body(request: Request) -> bytes:
    """Stop reading once a Slack event exceeds the local request limit."""
    body = bytearray()
    async for chunk in request.stream():
        if len(body) + len(chunk) > MAX_SLACK_EVENT_BYTES:
            raise HTTPException(status_code=413, detail="Slack event is too large")
        body.extend(chunk)
    return bytes(body)


class _EventType(BaseModel):
    type: str = Field(min_length=1)


class _EventEnvelope(BaseModel):
    type: str = Field(min_length=1)
    challenge: str | None = None
    event: _EventType | None = None
