"""Check Slack event signatures, challenge handling, and prompt acknowledgement."""

import json
from time import time

from fastapi import FastAPI
from fastapi.testclient import TestClient
from slack_sdk.signature import SignatureVerifier

from slack_parquet_viewer.domain.work_object_open import WorkObjectOpen
from slack_parquet_viewer.slack.events_api import MAX_SLACK_EVENT_BYTES, create_slack_events_router
from slack_parquet_viewer.slack.file_access import APP_FILE_REF_TYPE


def test_signed_url_verification_echoes_the_challenge() -> None:
    client, opened, verifier = _app()
    body = json.dumps({"type": "url_verification", "challenge": "proof-123"}).encode()

    with client:
        response = client.post("/slack/events", content=body, headers=_signed_headers(verifier, body))

    assert response.status_code == 200
    assert response.text == "proof-123"
    assert response.headers["cache-control"] == "no-store"
    assert opened == []


def test_verified_work_object_click_is_passed_to_background_handler() -> None:
    client, opened, verifier = _app()
    body = _event_body()

    with client:
        response = client.post("/slack/events", content=body, headers=_signed_headers(verifier, body))

    assert response.status_code == 200
    assert len(opened) == 1
    assert opened[0].user_id == "U123"
    assert opened[0].entity_id == "F123"


def test_unsigned_or_oversized_events_do_not_run_handler() -> None:
    client, opened, verifier = _app()
    body = _event_body()

    with client:
        assert client.post("/slack/events", content=body).status_code == 401
        assert (
            client.post(
                "/slack/events", content=body.replace(b"U123", b"U999"), headers=_signed_headers(verifier, body)
            ).status_code
            == 401
        )
        assert client.post("/slack/events", content=b"x" * (MAX_SLACK_EVENT_BYTES + 1)).status_code == 413

    assert opened == []


def test_unrelated_events_are_acknowledged_without_work() -> None:
    client, opened, verifier = _app()
    body = json.dumps({"type": "event_callback", "event": {"type": "message"}}).encode()

    with client:
        response = client.post("/slack/events", content=body, headers=_signed_headers(verifier, body))

    assert response.status_code == 200
    assert opened == []


def test_malformed_signed_work_object_event_is_rejected() -> None:
    client, opened, verifier = _app()
    payload = json.loads(_event_body())
    del payload["event"]["user"]
    body = json.dumps(payload).encode()

    with client:
        response = client.post("/slack/events", content=body, headers=_signed_headers(verifier, body))

    assert response.status_code == 400
    assert opened == []


def _app() -> tuple[TestClient, list[WorkObjectOpen], SignatureVerifier]:
    opened: list[WorkObjectOpen] = []

    async def on_open(event: WorkObjectOpen) -> None:
        opened.append(event)

    verifier = SignatureVerifier("test signing secret")
    app = FastAPI()
    app.include_router(create_slack_events_router(verifier, on_open))
    return TestClient(app), opened, verifier


def _signed_headers(verifier: SignatureVerifier, body: bytes) -> dict[str, str]:
    timestamp = str(int(time()))
    signature = verifier.generate_signature(timestamp=timestamp, body=body)
    assert signature is not None
    return {"X-Slack-Request-Timestamp": timestamp, "X-Slack-Signature": signature}


def _event_body() -> bytes:
    return json.dumps(
        {
            "type": "event_callback",
            "team_id": "T123",
            "event": {
                "type": "entity_details_requested",
                "user": "U123",
                "external_ref": {"id": "F123", "type": APP_FILE_REF_TYPE},
                "entity_url": "https://viewer.example.com/files/F123",
                "channel": "C123",
                "message_ts": "123.456",
                "trigger_id": "trigger-123",
            },
        }
    ).encode()
