"""Keep Slack frame ancestors and the app's viewer-origin rules together."""

from urllib.parse import urlsplit

_SLACK_CLIENT_DOMAINS = ("slack.com", "slack-gov.com", "slack-mcps.com")
_SLACK_MOBILE_HOST = "slack-mcps-host.com"
_SLACK_DOMAINS = (*_SLACK_CLIENT_DOMAINS, _SLACK_MOBILE_HOST)
# https://docs.slack.dev/messaging/work-objects-embeds/#required-configurations
SLACK_FRAME_ANCESTORS = " ".join(
    [*(f"https://*.{domain}" for domain in _SLACK_CLIENT_DOMAINS), f"https://{_SLACK_MOBILE_HOST}"]
)


def validate_viewer_origin(viewer_origin: str) -> str:
    """Return a plain HTTPS origin outside Slack's domains, without a trailing slash.

    This checks URL structure, not public reachability or domain ownership.
    """
    try:
        parts = urlsplit(viewer_origin)
        host = parts.hostname
        valid = (
            parts.scheme == "https"
            and host is not None
            and parts.path in ("", "/")
            and not parts.query
            and not parts.fragment
            and parts.username is None
            and parts.password is None
            and parts.port in (None, 443)
            and not any(host == domain or host.endswith("." + domain) for domain in _SLACK_DOMAINS)
        )
    except ValueError as error:
        raise ValueError("Viewer origin must be an HTTPS origin outside Slack's domains") from error
    if not valid:
        raise ValueError("Viewer origin must be an HTTPS origin outside Slack's domains")
    return viewer_origin.rstrip("/")
