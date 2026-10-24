"""Build hosted pilot configurations with temporary storage paths and validated limits."""

from polyfactory import Require
from polyfactory.factories.pydantic_factory import ModelFactory
from pydantic import SecretBytes, SecretStr

from rowside.hosted.config import HostedPilotConfig


class HostedPilotConfigFactory(ModelFactory[HostedPilotConfig]):
    __use_defaults__ = True

    team_id = "T123"
    bot_token = SecretStr("xoxb-test")
    signing_secret = SecretStr("test signing secret")
    client_id = "test-client-id"
    client_secret = SecretStr("test-client-secret")
    viewer_origin = "https://viewer.example.com"
    viewer_signing_key = SecretBytes(b"v" * 32)
    oauth_database = Require()
    private_file_root = Require()
    supervisor_url = "http://127.0.0.1:9009"
    supervisor_api_token = SecretStr("s" * 32)
