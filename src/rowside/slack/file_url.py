"""Private Slack download URL validator (`private_slack_file_target`).

Extracts a request target (`path` plus optional `?query`) only for plain HTTPS
URLs on `files.slack.com` so OAuth tokens are never sent to another host or port.
"""

from urllib.parse import urlsplit


def private_slack_file_target(url: str) -> str:
    """Validate an `https://files.slack.com/...` URL and return its `path[?query]` target.

    Rejects non-HTTPS schemes, other hostnames, explicit ports, credentials,
    fragments, or paths not starting with `/`.

    Raises:
        ValueError: If `url` fails parsing or any host/scheme/path restriction.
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
    except ValueError:
        raise ValueError("Unexpected private Slack file URL") from None
    if not valid:
        raise ValueError("Unexpected private Slack file URL")
    return parts.path + (f"?{parts.query}" if parts.query else "")
