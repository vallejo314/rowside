"""Check hosted configuration limits and temporary storage paths."""

from pathlib import Path

import pytest
from polyfactory.exceptions import MissingBuildKwargException
from pydantic import ValidationError

from tests.factories.hosted_config import HostedPilotConfigFactory


def test_hosted_config_factory_requires_paths_and_validates_limits(tmp_path: Path) -> None:
    oauth_database = tmp_path / "oauth.sqlite3"
    private_file_root = tmp_path / "private"
    config = HostedPilotConfigFactory.build(oauth_database=oauth_database, private_file_root=private_file_root)

    assert config.oauth_database == oauth_database
    assert config.private_file_root == private_file_root
    assert config.db_resources_file is None
    assert config.workspace_root == Path(".")

    with pytest.raises(MissingBuildKwargException):
        HostedPilotConfigFactory.build(private_file_root=private_file_root)
    with pytest.raises(ValidationError, match="Pending export memory"):
        HostedPilotConfigFactory.build(
            oauth_database=oauth_database, private_file_root=private_file_root, pending_export_mib=1
        )
