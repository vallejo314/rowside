"""Check the signed Work Object event boundary before any file access."""

import json
from time import time

import pytest
from slack_sdk.signature import SignatureVerifier

from rowside.domain.work_object_open import WorkObjectOpen
from rowside.slack.work_object_open import (
    InvalidWorkObjectEventError,
    UntrustedSlackRequestError,
    parse_verified_work_object_open,
)


def test_signed_work_object_open_keeps_actor_and_entity_context() -> None:
    verifier = SignatureVerifier("test signing secret")
    body = _event_body()

    opened = parse_verified_work_object_open(body, _signed_headers(verifier, body), verifier)

    assert opened == WorkObjectOpen(
        team_id="T123",
        user_id="U123",
        entity_id="file-ref-123",
        entity_type="file",
        entity_url="https://viewer.example.com/files/file-ref-123",
        channel_id="C123",
        message_ts="123.456",
        trigger_id="trigger-123",
    )


def test_tampered_or_stale_work_object_request_is_rejected() -> None:
    verifier = SignatureVerifier("test signing secret")
    body = _event_body()
    headers = _signed_headers(verifier, body)

    with pytest.raises(UntrustedSlackRequestError):
        parse_verified_work_object_open(body.replace(b"U123", b"U999"), headers, verifier)
    with pytest.raises(UntrustedSlackRequestError):
        parse_verified_work_object_open(
            body, _signed_headers(verifier, body, timestamp=str(int(time()) - 360)), verifier
        )


def test_malformed_timestamp_fails_closed() -> None:
    verifier = SignatureVerifier("test signing secret")
    body = _event_body()

    with pytest.raises(UntrustedSlackRequestError):
        parse_verified_work_object_open(body, _signed_headers(verifier, body, timestamp="invalid"), verifier)


@pytest.mark.parametrize("change", [{"user": ""}, {"type": "other_event"}])
def test_signed_event_needs_work_object_context(change: dict[str, str]) -> None:
    verifier = SignatureVerifier("test signing secret")
    payload = json.loads(_event_body())
    payload["event"].update(change)
    body = json.dumps(payload).encode("utf-8")

    with pytest.raises(InvalidWorkObjectEventError):
        parse_verified_work_object_open(body, _signed_headers(verifier, body), verifier)


def _event_body() -> bytes:
    return json.dumps(
        {
            "type": "event_callback",
            "team_id": "T123",
            "event": {
                "type": "entity_details_requested",
                "user": "U123",
                "external_ref": {"id": "file-ref-123", "type": "file"},
                "entity_url": "https://viewer.example.com/files/file-ref-123",
                "channel": "C123",
                "message_ts": "123.456",
                "trigger_id": "trigger-123",
                "event_ts": "123.457",
            },
        }
    ).encode("utf-8")


def _signed_headers(verifier: SignatureVerifier, body: bytes, *, timestamp: str | None = None) -> dict[str, str]:
    timestamp = timestamp if timestamp is not None else str(int(time()))
    signature = verifier.generate_signature(timestamp=timestamp, body=body)
    assert signature is not None
    return {"X-Slack-Request-Timestamp": timestamp, "X-Slack-Signature": signature}
