"""Slack Work Object request-signature verifier and event parser.

Checks raw Slack signatures and timestamps separately from file or database
authorization, then parses `entity_details_requested` payloads into
`WorkObjectOpen`.
"""

from __future__ import annotations

from collections.abc import Mapping
from typing import Literal

from pydantic import BaseModel, ValidationError
from slack_sdk.signature import SignatureVerifier

from rowside.domain.work_object_open import WorkObjectOpen


class UntrustedSlackRequestError(ValueError):
    """Raised when a Slack HTTP request fails signature or timestamp verification."""


class InvalidWorkObjectEventError(ValueError):
    """Raised when a signed Slack event lacks valid `entity_details_requested` fields."""


class _ExternalRef(BaseModel):
    id: str
    type: str


class _DetailsEvent(BaseModel):
    type: Literal["entity_details_requested"]
    user: str
    external_ref: _ExternalRef
    entity_url: str
    channel: str | None = None
    message_ts: str | None = None
    thread_ts: str | None = None
    trigger_id: str


class _EventEnvelope(BaseModel):
    type: Literal["event_callback"]
    team_id: str
    event: _DetailsEvent


def parse_verified_work_object_open(
    body: bytes, headers: Mapping[str, str], verifier: SignatureVerifier
) -> WorkObjectOpen:
    """Verify Slack's raw HTTP signature and parse an `entity_details_requested` event.

    Checks `body` and `headers` via `verify_slack_request` before validating
    the JSON envelope. Returning `WorkObjectOpen` proves Slack signed the click
    payload; it does not authorize file, database, or browser access.

    Raises:
        UntrustedSlackRequestError: If the signature or timestamp is invalid.
        InvalidWorkObjectEventError: If the signed JSON is not a valid Work
            Object open event.
    """
    verify_slack_request(body, headers, verifier)

    try:
        envelope = _EventEnvelope.model_validate_json(body)
    except ValidationError as error:
        raise InvalidWorkObjectEventError("Invalid Work Object open event") from error
    return _to_open(envelope)


def parse_work_object_open_from_bolt(body: Mapping[str, object]) -> WorkObjectOpen:
    """Parse a Bolt-verified event mapping into `WorkObjectOpen`.

    Raises:
        InvalidWorkObjectEventError: If `body` is not a valid
            `entity_details_requested` event payload.
    """
    try:
        envelope = _EventEnvelope.model_validate(body)
    except ValidationError as error:
        raise InvalidWorkObjectEventError("Invalid Work Object open event") from error
    return _to_open(envelope)


def verify_slack_request(body: bytes, headers: Mapping[str, str], verifier: SignatureVerifier) -> None:
    """Verify raw Slack request bytes and headers via `verifier.is_valid_request`.

    Raises:
        UntrustedSlackRequestError: If verification returns `False` or raises
            `ValueError` / `UnicodeError`.
    """
    try:
        valid = verifier.is_valid_request(body, headers)
    except (ValueError, UnicodeError) as error:
        raise UntrustedSlackRequestError("Invalid Slack request signature") from error
    if not valid:
        raise UntrustedSlackRequestError("Invalid Slack request signature")


def _to_open(envelope: _EventEnvelope) -> WorkObjectOpen:
    """Keep transport parsing separate from the clicked file context."""
    try:
        return WorkObjectOpen(
            team_id=envelope.team_id,
            user_id=envelope.event.user,
            entity_id=envelope.event.external_ref.id,
            entity_type=envelope.event.external_ref.type,
            entity_url=envelope.event.entity_url,
            channel_id=envelope.event.channel,
            message_ts=envelope.event.message_ts,
            thread_ts=envelope.event.thread_ts,
            trigger_id=envelope.event.trigger_id,
        )
    except ValidationError as error:
        raise InvalidWorkObjectEventError("Invalid Work Object open event") from error
