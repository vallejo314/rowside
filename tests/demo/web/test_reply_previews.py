"""Check the retained reply previews served by the local demo API."""

import asyncio
import json
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

import rowside.demo.web.server as server
from rowside.demo.web.shared_views import DemoViewPublisher
from rowside.domain.saved_view import SavedSource, SavedView, SavedViewDefinition
from rowside.domain.viewer_launch import SlackThread


def test_reply_previews_evict_the_oldest_and_keep_insertion_order(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    publisher = DemoViewPublisher()
    thread = SlackThread(channel_id="demo", thread_ts="1.0")

    async def post_replies() -> None:
        for index in range(101):
            await publisher.post(_view(index), thread, f"{index:032x}")

    asyncio.run(post_replies())
    with _client(tmp_path, monkeypatch, publisher) as client:
        response = client.get("/api/example/shared-replies")

    assert response.status_code == 200
    replies = response.json()
    assert len(replies) == 100
    assert [reply["viewer_path"] for reply in replies] == [f"/?shared_view={index:032x}" for index in range(1, 101)]
    assert replies[0]["ts"] == "3.0"
    assert replies[-1]["ts"] == "102.0"


def test_reply_rename_keeps_message_identity_and_viewer_link(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    publisher = DemoViewPublisher()
    view = _view(1)
    thread = SlackThread(channel_id="demo", thread_ts="1.0")
    message = asyncio.run(publisher.post(view, thread, "a" * 32))
    with _client(tmp_path, monkeypatch, publisher) as client:
        original = client.get("/api/example/shared-replies").json()[0]
        asyncio.run(publisher.rename(view.model_copy(update={"name": "Renamed View", "revision": 2}), message))
        replies = client.get("/api/example/shared-replies").json()

    assert len(replies) == 1
    updated = replies[0]
    assert set(updated) == {"channel", "thread_ts", "ts", "text", "metadata", "viewer_path"}
    for field in ("channel", "thread_ts", "ts", "viewer_path"):
        assert updated[field] == original[field]
    assert updated["text"] == "Open shared view: Renamed View"
    assert updated["metadata"] != original["metadata"]
    metadata = json.dumps(updated["metadata"])
    assert "Renamed View" in metadata
    assert "private query text" not in metadata


def _client(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, publisher: DemoViewPublisher) -> TestClient:
    source = tmp_path / "orders.csv"
    source.write_text("id\n1\n", encoding="utf-8")
    monkeypatch.setattr(server, "DemoViewPublisher", lambda: publisher)
    return TestClient(server.create_app(source, state_directory=tmp_path / "state"))


def _view(index: int) -> SavedView:
    return SavedView(
        id=f"{index:032x}",
        name=f"View {index}",
        revision=1,
        kind="shared",
        definition=SavedViewDefinition(source=SavedSource(file_id="F1"), sql="SELECT 'private query text'"),
    )
