"""Build HTTP responses for Slack SDK failure tests without network connections."""

import asyncio
from unittest.mock import Mock

from aiohttp import ClientResponse, RequestInfo
from aiohttp.helpers import TimerNoop
from multidict import CIMultiDict, CIMultiDictProxy
from yarl import URL


def http_error_response(status: int) -> ClientResponse:
    """Create an aiohttp response without a connection or a real session."""
    url = URL("https://slack.com/api/test")
    headers = CIMultiDictProxy(CIMultiDict[str]())
    response = ClientResponse(
        "POST",
        url,
        writer=None,
        continue100=None,
        timer=TimerNoop(),
        request_info=RequestInfo(url, "POST", headers, url),
        traces=[],
        loop=asyncio.get_running_loop(),
        session=Mock(),
        stream_writer=Mock(output_size=0),
    )
    response.status = status
    response._headers = headers
    return response


def http_body_response(status: int, body: bytes, *, content_type: str) -> ClientResponse:
    """Populate a response body for the SDK's real decoding and validation path."""
    response = http_error_response(status)
    response._body = body
    response._headers = CIMultiDictProxy(CIMultiDict({"Content-Type": content_type}))
    return response
