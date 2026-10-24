"""Build valid mocked Slack SDK file metadata."""

from itertools import count
from typing import TypedDict

from polyfactory import PostGenerated, Use
from polyfactory.factories import TypedDictFactory

_file_ids = count(1)


class SlackFileMetadata(TypedDict):
    id: str
    name: str
    size: int
    file_access: str
    is_external: bool
    url_private_download: str


class SlackFileMetadataFactory(TypedDictFactory[SlackFileMetadata]):
    id = Use(lambda: f"F{next(_file_ids)}")
    name = "orders.parquet"
    size = 1024
    file_access = "visible"
    is_external = False
    url_private_download = PostGenerated(
        lambda _name, values: f"https://files.slack.com/files-pri/T123-{values['id']}/download/{values['name']}"
    )
