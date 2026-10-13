"""Validate Slack download URLs before attaching an OAuth token."""

from urllib.parse import urlsplit


def private_slack_file_target(url: str) -> str:
    """Return the path and query for an HTTPS URL on files.slack.com.

    Raises:
        ValueError: If the URL could send the token to a different host or port.
    """
    try:
        parts = urlsplit(url)
        valid = (
            parts.scheme == "https"
            and parts.hostname == "files.slack.com"
            and parts.port is None
            and parts.username is None
            and parts.password is None
            and not parts.fragment
            and parts.path.startswith("/")
        )
    except ValueError as error:
        raise ValueError("Unexpected private Slack file URL") from error
    if not valid:
        raise ValueError("Unexpected private Slack file URL")
    return parts.path + (f"?{parts.query}" if parts.query else "")
