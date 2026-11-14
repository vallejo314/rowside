"""Check private URL validation before a request carries a Slack token."""

import traceback

import pytest

from rowside.slack.file_url import private_slack_file_target


def test_private_download_url_returns_the_request_target() -> None:
    assert private_slack_file_target("https://files.slack.com/files-pri/T123-F123/download/x.parquet") == (
        "/files-pri/T123-F123/download/x.parquet"
    )


@pytest.mark.parametrize(
    "url",
    [
        "https://files.slack.com.evil.test/file",
        "https://files.slack.com:444/file",
        "http://files.slack.com/file",
    ],
    ids=["other-host", "explicit-port", "plain-http"],
)
def test_private_download_url_rejects_other_hosts_ports_or_schemes(url: str) -> None:
    with pytest.raises(ValueError):
        private_slack_file_target(url)


def test_invalid_port_details_do_not_escape_url_validation() -> None:
    url = "https://files.slack.com:response-sentinel/file"
    with pytest.raises(ValueError) as raised:
        private_slack_file_target(url)
    assert "response-sentinel" not in "".join(traceback.format_exception(raised.value))
