"""Verify and parse a Slack Work Object open event."""

from __future__ import annotations

from collections.abc import Mapping
from typing import Literal

from pydantic import BaseModel, ValidationError
from slack_sdk.signature import SignatureVerifier

from rowside.domain.work_object_open import WorkObjectOpen


class UntrustedSlackRequestError(ValueError):
    """Report a request with an invalid Slack signature or timestamp."""


class InvalidWorkObjectEventError(ValueError):
    """Report a signed request that lacks the required Work Object fields."""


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
    """Verify Slack's raw request before reading the Work Object fields.

    Args:
        body: Unmodified HTTP request bytes.
        headers: HTTP headers containing Slack's signature and timestamp.
        verifier: SDK verifier configured with this app's signing secret.

    Returns:
        The actor, entity reference, and callback context. This does not
        authorize file access or later iframe and browser requests.

    Raises:
        UntrustedSlackRequestError: If the signature or timestamp is invalid.
        InvalidWorkObjectEventError: If a signed request lacks required event fields.
    """
    verify_slack_request(body, headers, verifier)

    try:
        envelope = _EventEnvelope.model_validate_json(body)
    except ValidationError as error:
        raise InvalidWorkObjectEventError("Invalid Work Object open event") from error
    return _to_open(envelope)


def parse_work_object_open_from_bolt(body: Mapping[str, object]) -> WorkObjectOpen:
    """Read typed click context after Bolt has verified the Slack request.

    Raises:
        InvalidWorkObjectEventError: If the signed body lacks required click fields.
    """
    try:
        envelope = _EventEnvelope.model_validate(body)
    except ValidationError as error:
        raise InvalidWorkObjectEventError("Invalid Work Object open event") from error
    return _to_open(envelope)


def verify_slack_request(body: bytes, headers: Mapping[str, str], verifier: SignatureVerifier) -> None:
    """Reject an HTTP request with an invalid signature or timestamp."""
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
