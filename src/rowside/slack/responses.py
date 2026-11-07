"""Read Slack SDK response data without assuming a valid JSON object."""

from collections.abc import Mapping

from slack_sdk.web.async_slack_response import AsyncSlackResponse


def response_data(response: object) -> Mapping[str, object]:
    """Return the SDK's object body, or an empty mapping for other response forms."""
    data = response.data if isinstance(response, AsyncSlackResponse) else response
    return data if isinstance(data, Mapping) else {}


def error_code(response: object) -> str | None:
    """Return only a string error code from an untrusted response body."""
    code = response_data(response).get("error")
    return code if isinstance(code, str) else None
