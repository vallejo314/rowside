"""Defensive Slack SDK response parsers (`response_data`, `error_code`).

Extract mapping payloads and string error codes from `AsyncSlackResponse` or
raw objects without assuming Slack returned a JSON object.
"""

from collections.abc import Mapping

from slack_sdk.web.async_slack_response import AsyncSlackResponse


def response_data(response: object) -> Mapping[str, object]:
    """Return `response.data` for an `AsyncSlackResponse` (or `response` itself) if it is a `Mapping`, else `{}`."""
    data = response.data if isinstance(response, AsyncSlackResponse) else response
    return data if isinstance(data, Mapping) else {}


def error_code(response: object) -> str | None:
    """Return the string `"error"` field from `response_data(response)`, or `None` if absent or non-string."""
    code = response_data(response).get("error")
    return code if isinstance(code, str) else None
