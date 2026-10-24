"""Build valid Work Object opens and Slack event bodies."""

import json
from itertools import count

from polyfactory import PostGenerated, Use
from polyfactory.factories.pydantic_factory import ModelFactory

from rowside.domain.work_object_open import WorkObjectOpen
from rowside.slack.file_access import APP_FILE_REF_TYPE

_entity_ids = count(1)


class WorkObjectOpenFactory(ModelFactory[WorkObjectOpen]):
    team_id = "T123"
    user_id = "U123"
    entity_id = Use(lambda: f"F{next(_entity_ids)}")
    entity_type = APP_FILE_REF_TYPE
    entity_url = PostGenerated(lambda _name, values: f"https://viewer.example.com/files/{values['entity_id']}")
    channel_id = "C123"
    message_ts = "123.456"
    thread_ts: str | None = None
    trigger_id = "trigger-123"


def work_object_event_body(opened: WorkObjectOpen | None = None) -> bytes:
    """Serialize a valid Work Object open as Slack event bytes."""
    item = opened if opened is not None else WorkObjectOpenFactory.build()
    event: dict[str, object] = {
        "type": "entity_details_requested",
        "user": item.user_id,
        "external_ref": {"id": item.entity_id, "type": item.entity_type},
        "entity_url": item.entity_url,
        "channel": item.channel_id,
        "message_ts": item.message_ts,
        "trigger_id": item.trigger_id,
    }
    if item.thread_ts is not None:
        event["thread_ts"] = item.thread_ts
    return json.dumps({"type": "event_callback", "team_id": item.team_id, "event": event}).encode("utf-8")
