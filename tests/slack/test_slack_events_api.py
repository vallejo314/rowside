"""Check Bolt's signed Events API boundary and prompt acknowledgement."""

import asyncio
import json
import logging
from collections.abc import Awaitable, Callable
from pathlib import Path
from threading import Event
from time import time

import pytest
from aiohttp import ClientResponse
from fastapi import FastAPI
from fastapi.testclient import TestClient
from slack_sdk.errors import SlackApiError
from slack_sdk.signature import SignatureVerifier

from rowside.auth.bolt_oauth import create_bolt_user_oauth
from rowside.domain.work_object_open import WorkObjectOpen
from rowside.slack.bolt_events import create_work_object_bolt_app
from rowside.slack.events_api import MAX_SLACK_EVENT_BYTES, create_slack_events_router
from tests.factories.slack_response import http_error_response
from tests.factories.work_object import WorkObjectOpenFactory, work_object_event_body


def test_signed_url_verification_echoes_the_challenge(tmp_path: Path) -> None:
    client, opened, verifier = _app(tmp_path)
    body = json.dumps({"type": "url_verification", "challenge": "proof-123"}).encode()

    with client:
        response = client.post("/slack/events", content=body, headers=_signed_headers(verifier, body))

    assert response.status_code == 200
    assert response.json() == {"challenge": "proof-123"}
    assert response.headers["cache-control"] == "no-store"
    assert opened == []


def test_verified_work_object_click_is_passed_to_bolt_listener(
    tmp_path: Path, caplog: pytest.LogCaptureFixture
) -> None:
    client, opened, verifier = _app(tmp_path)
    body = _event_body()

    with caplog.at_level(logging.INFO, logger="rowside"), client:
        response = client.post("/slack/events", content=body, headers=_signed_headers(verifier, body))

    assert response.status_code == 200
    assert len(opened) == 1
    assert opened[0].user_id == "U123"
    assert opened[0].entity_id == "F123"
    assert "work_object_open received" in caplog.text
    assert "slack_event_delivery acknowledged status=200" in caplog.text
    assert "F123" not in caplog.text
    assert "trigger-123" not in caplog.text


def test_bolt_acknowledges_before_file_access_work(tmp_path: Path) -> None:
    allow_work = Event()
    completed = Event()

    async def on_open(_opened: WorkObjectOpen) -> None:
        await asyncio.to_thread(allow_work.wait)
        completed.set()

    client, _opened, verifier = _app(tmp_path, on_open=on_open, process_before_response=False)
    body = _event_body()
    with client:
        response = client.post("/slack/events", content=body, headers=_signed_headers(verifier, body))
        assert response.status_code == 200
        assert not completed.is_set()
        allow_work.set()
        assert completed.wait(2)


def test_unsigned_or_oversized_events_do_not_run_handler(tmp_path: Path) -> None:
    client, opened, verifier = _app(tmp_path)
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


def test_unrelated_events_are_acknowledged_without_work(tmp_path: Path) -> None:
    client, opened, verifier = _app(tmp_path)
    body = json.dumps({"type": "event_callback", "team_id": "T123", "event": {"type": "message"}}).encode()

    with client:
        response = client.post("/slack/events", content=body, headers=_signed_headers(verifier, body))

    assert response.status_code == 200
    assert opened == []


def test_malformed_signed_work_object_event_does_not_run_handler(
    tmp_path: Path, caplog: pytest.LogCaptureFixture
) -> None:
    client, opened, verifier = _app(tmp_path)
    payload = json.loads(_event_body())
    del payload["event"]["user"]
    body = json.dumps(payload).encode()

    with caplog.at_level(logging.INFO, logger="rowside"), client:
        response = client.post("/slack/events", content=body, headers=_signed_headers(verifier, body))

    assert response.status_code == 200
    assert opened == []
    assert "work_object_open invalid_payload" in caplog.text
    assert "U123" not in caplog.text


def test_other_workspace_cannot_run_handler(tmp_path: Path) -> None:
    client, opened, verifier = _app(tmp_path)
    payload = json.loads(_event_body())
    payload["team_id"] = "T999"
    body = json.dumps(payload).encode()

    with client:
        client.post("/slack/events", content=body, headers=_signed_headers(verifier, body))

    assert opened == []


@pytest.mark.parametrize("raw_http", [False, True], ids=["object-response", "raw-http-response"])
def test_listener_logging_preserves_the_original_api_failure(
    tmp_path: Path, caplog: pytest.LogCaptureFixture, raw_http: bool
) -> None:
    raised: list[SlackApiError] = []
    received: list[Exception] = []

    async def fail_open(_opened: WorkObjectOpen) -> None:
        response = http_error_response(503) if raw_http else {"error": "ratelimited"}
        failure = SlackApiError("Synthetic Slack failure", response)  # type: ignore[no-untyped-call]
        raised.append(failure)
        try:
            raise failure
        finally:
            if isinstance(response, ClientResponse):
                response.close()

    async def record_error(error: Exception) -> None:
        received.append(error)

    client, _opened, verifier = _app(tmp_path, on_open=fail_open, on_error=record_error)
    body = _event_body()
    with caplog.at_level(logging.ERROR, logger="rowside.slack.bolt_events"), client:
        response = client.post("/slack/events", content=body, headers=_signed_headers(verifier, body))

    assert response.status_code == 500
    assert received == raised
    expected_code = "unknown" if raw_http else "ratelimited"
    assert f"work_object_open slack_api_error={expected_code}" in caplog.text


def _app(
    tmp_path: Path,
    *,
    on_open: Callable[[WorkObjectOpen], Awaitable[None]] | None = None,
    on_error: Callable[[Exception], Awaitable[None]] | None = None,
    process_before_response: bool = True,
) -> tuple[TestClient, list[WorkObjectOpen], SignatureVerifier]:
    opened: list[WorkObjectOpen] = []

    async def record_open(event: WorkObjectOpen) -> None:
        opened.append(event)

    verifier = SignatureVerifier("test signing secret")
    oauth = create_bolt_user_oauth(
        client_id="test-client-id",
        client_secret="test-client-secret",
        viewer_origin="https://viewer.example.com",
        database=tmp_path / "oauth.sqlite3",
    )
    bolt_app = create_work_object_bolt_app(
        signing_secret="test signing secret",
        bot_token="xoxb-test",
        team_id="T123",
        oauth=oauth,
        on_open=on_open if on_open is not None else record_open,
        process_before_response=process_before_response,
    )
    if on_error is not None:
        bolt_app.error(on_error)
    app = FastAPI()
    app.include_router(create_slack_events_router(bolt_app))
    return TestClient(app), opened, verifier


def _signed_headers(verifier: SignatureVerifier, body: bytes) -> dict[str, str]:
    timestamp = str(int(time()))
    signature = verifier.generate_signature(timestamp=timestamp, body=body)
    assert signature is not None
    return {"X-Slack-Request-Timestamp": timestamp, "X-Slack-Signature": signature}


def _event_body() -> bytes:
    return work_object_event_body(WorkObjectOpenFactory.build(entity_id="F123"))
