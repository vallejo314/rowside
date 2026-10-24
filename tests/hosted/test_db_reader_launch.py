"""Exercise a signed database Item click without a Slack file grant."""

import json
from pathlib import Path
from threading import Event
from time import time
from typing import Any, cast
from unittest.mock import AsyncMock
from urllib.parse import parse_qs, urlsplit

from fastapi.testclient import TestClient
from pydantic import SecretBytes, SecretStr
from slack_sdk.signature import SignatureVerifier
from slack_sdk.web.async_client import AsyncWebClient

from rowside.hosted.app import create_hosted_app
from rowside.hosted.config import HostedPilotConfig
from rowside.slack.db_reader_card import DB_READER_REF_TYPE, database_reader_card_metadata


def test_signed_item_issues_db_scope_without_file_oauth_and_rejects_file_routes(tmp_path: Path) -> None:
    client, bot, presented, verifier = _app(tmp_path)
    click = _click("U123")

    with client:
        response = client.post("/slack/events", content=click, headers=_signed_headers(verifier, click))
        assert response.status_code == 200
        assert presented.wait(2)
        metadata = bot.api_call.await_args.kwargs["json"]["metadata"]
        assert metadata["entity_type"] == "slack#/entities/item"
        assert metadata["url"] == "https://viewer.example.com/reader"
        assert "password" not in json.dumps(metadata)
        preview = metadata["entity_payload"]["attributes"]["full_size_preview"]["preview_url"]
        ticket = parse_qs(urlsplit(preview).query)["ticket"][0]

        assert client.get("/reader").status_code == 200
        assert client.get("/embed/viewer", params={"ticket": ticket}).status_code == 200
        exchange = client.post("/api/viewer/session", json={"ticket": ticket})
        assert exchange.status_code == 200
        assert client.post("/api/viewer/session", json={"ticket": ticket}).status_code == 401
        bearer = {"Authorization": f"Bearer {exchange.json()['token']}"}
        assert client.get("/api/viewer/session", headers=bearer).json() == {
            "kind": "database",
            "team_id": "T123",
            "user_id": "U123",
        }
        resources = client.get("/api/viewer/database/resources", headers=bearer)
        assert resources.json() == [{"id": "demo-analytics", "label": "Demo Analytics", "kind": "postgres"}]
        assert resources.headers["cache-control"] == "no-store"
        launch = client.get("/api/viewer/database/launch", headers=bearer)
        assert launch.status_code == 200
        assert launch.json()["launch"]["thread"] == {"channel_id": "C123", "thread_ts": "123.456"}
        state_path = "/api/viewer/database/demo-analytics/state"
        assert client.get(state_path, headers=bearer).status_code == 200
        assert client.get(state_path).status_code == 401
        assert client.get("/api/viewer/state", headers=bearer).status_code == 403
        save_path = "/api/viewer/database/demo-analytics/views"
        definition = {
            "version": 2,
            "source": {"kind": "database", "resource_id": "demo-analytics"},
            "sql": "SELECT order_id FROM demo.orders",
        }
        saved = client.post(save_path, headers=bearer, json={"name": "Orders", "definition": definition})
        assert saved.status_code == 200, saved.text
        assert client.get(state_path, headers=bearer).json()["views"][0]["id"] == saved.json()["id"]
        wrong_source = {**definition, "source": {"kind": "database", "resource_id": "other-data"}}
        assert (
            client.post(save_path, headers=bearer, json={"name": "Wrong", "definition": wrong_source}).status_code
            == 422
        )
        assert client.get("/api/viewer/source", headers=bearer).status_code == 403
        assert client.get("/api/viewer/database/resources").status_code == 401


def test_signed_item_denies_unlisted_users_and_wrong_canonical_url(tmp_path: Path) -> None:
    client, bot, presented, verifier = _app(tmp_path)

    with client:
        denied = _click("U999")
        assert (
            client.post("/slack/events", content=denied, headers=_signed_headers(verifier, denied)).status_code == 200
        )
        assert presented.wait(2)
        assert bot.api_call.await_args.kwargs["json"]["error"] == {"status": "restricted"}

        presented.clear()
        bot.api_call.reset_mock()
        wrong = _click("U123", entity_url="https://viewer.example.com/files/F123")
        assert client.post("/slack/events", content=wrong, headers=_signed_headers(verifier, wrong)).status_code == 200
        assert presented.wait(2)
        assert bot.api_call.await_args.kwargs["json"]["error"] == {"status": "not_found"}


def test_public_item_card_contains_no_resource_connection_details() -> None:
    card = database_reader_card_metadata("https://viewer.example.com")
    entity = card["entities"][0]
    assert entity["external_ref"] == {"id": "reader", "type": DB_READER_REF_TYPE}
    assert entity["entity_type"] == "slack#/entities/item"
    assert entity["entity_payload"]["attributes"]["title"]["text"] == "PostgreSQL Reader"
    assert "?ticket=" not in json.dumps(card)


def _app(tmp_path: Path) -> tuple[TestClient, AsyncMock, Event, SignatureVerifier]:
    secret = tmp_path / "reader.secret"
    secret.write_text("fictional", encoding="utf-8")
    registry = tmp_path / "resources.json"
    registry.write_text(
        json.dumps(
            {
                "resources": [
                    {
                        "id": "demo-analytics",
                        "label": "Demo Analytics",
                        "kind": "postgres",
                        "team_id": "T123",
                        "allowed_user_ids": ["U123"],
                        "host": "db",
                        "port": 5432,
                        "database": "rowside_demo",
                        "username": "rowside_reader",
                        "password_file": "reader.secret",
                        "docker_network": "rowside-pg-demo_database",
                        "transport": "isolated_local",
                    }
                ]
            }
        ),
        encoding="utf-8",
    )
    config = HostedPilotConfig(
        team_id="T123",
        bot_token=SecretStr("xoxb-test"),
        signing_secret=SecretStr("test signing secret"),
        client_id="test-client-id",
        client_secret=SecretStr("test-client-secret"),
        viewer_origin="https://viewer.example.com",
        viewer_signing_key=SecretBytes(b"v" * 32),
        oauth_database=tmp_path / "oauth.sqlite3",
        private_file_root=tmp_path / "private",
        state_directory=tmp_path / "viewer-state",
        supervisor_url="http://127.0.0.1:9009",
        supervisor_api_token=SecretStr("s" * 32),
        db_resources_file=registry,
        workspace_root=tmp_path,
    )
    bot = AsyncMock(spec=AsyncWebClient)
    presented = Event()

    async def record_details(_method: str, **_kwargs: Any) -> dict[str, bool]:
        presented.set()
        return {"ok": True}

    bot.api_call.side_effect = record_details
    frontend = tmp_path / "dist"
    (frontend / "assets").mkdir(parents=True)
    (frontend / "index.html").write_text("<html>Rowside</html>", encoding="utf-8")
    app = create_hosted_app(config, bot_client=cast(AsyncWebClient, bot), frontend_dist=frontend)
    return (
        TestClient(app, base_url="https://viewer.example.com"),
        bot,
        presented,
        SignatureVerifier("test signing secret"),
    )


def _click(user_id: str, *, entity_url: str = "https://viewer.example.com/reader") -> bytes:
    return json.dumps(
        {
            "type": "event_callback",
            "team_id": "T123",
            "event": {
                "type": "entity_details_requested",
                "user": user_id,
                "external_ref": {"id": "reader", "type": DB_READER_REF_TYPE},
                "entity_url": entity_url,
                "channel": "C123",
                "message_ts": "123.456",
                "trigger_id": "trigger-123",
            },
        }
    ).encode()


def _signed_headers(verifier: SignatureVerifier, body: bytes) -> dict[str, str]:
    timestamp = str(int(time()))
    signature = verifier.generate_signature(timestamp=timestamp, body=body)
    assert signature is not None
    return {"X-Slack-Request-Timestamp": timestamp, "X-Slack-Signature": signature}
