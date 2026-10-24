"""Check Work Object opens and event bodies with changed actor or thread data."""

import json

import pytest
from pydantic import ValidationError

from tests.factories.work_object import WorkObjectOpenFactory, work_object_event_body


def test_work_object_factory_builds_valid_events_with_overrides() -> None:
    opened = WorkObjectOpenFactory.build(user_id="U456", thread_ts="123.456")
    named = WorkObjectOpenFactory.build(entity_id="F123")
    next_opened = WorkObjectOpenFactory.build()

    assert opened.user_id == "U456"
    assert opened.thread_ts == "123.456"
    assert opened.entity_url.endswith(f"/{opened.entity_id}")
    assert named.entity_url.endswith("/F123")
    assert int(next_opened.entity_id[1:]) == int(opened.entity_id[1:]) + 1
    event = json.loads(work_object_event_body(opened))["event"]
    assert event["external_ref"] == {"id": opened.entity_id, "type": opened.entity_type}
    assert event["thread_ts"] == "123.456"
    with pytest.raises(ValidationError, match="thread_ts"):
        WorkObjectOpenFactory.build(thread_ts="not-a-timestamp")
