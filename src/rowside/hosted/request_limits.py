"""ASGI body-size limit middleware (`ViewerRequestLimitsMiddleware`) for viewer POST requests.

Streams and counts raw request bytes against `MAX_SESSION_BODY_BYTES` (4 KiB)
and `MAX_VIEWER_BODY_BYTES` (1 MiB) before FastAPI buffers or parses JSON so
oversized payloads fail early with HTTP 413.
"""

from starlette.responses import JSONResponse
from starlette.types import ASGIApp, Message, Receive, Scope, Send

# Allow a maximum-length ticket even when each Unicode character is JSON-escaped.
MAX_SESSION_BODY_BYTES = 4 * 1024
# Cover maximum-length Unicode SQL plus filters within one aggregate request budget.
MAX_VIEWER_BODY_BYTES = 1024 * 1024


class ViewerRequestLimitsMiddleware:
    """Enforce raw byte caps on HTTP `POST` bodies mounted under `/api/viewer`.

    Non-HTTP scopes and non-POST requests pass straight through. For `POST`
    requests, strips `root_path` and caps `/session` at
    `MAX_SESSION_BODY_BYTES` (4 KiB) and all other routes at
    `MAX_VIEWER_BODY_BYTES` (1 MiB). Returns HTTP 413 with
    `Cache-Control: no-store` as soon as a chunk exceeds the limit, or replays
    the buffered body once to the downstream app.
    """

    def __init__(self, app: ASGIApp) -> None:
        """Wrap the viewer ASGI app with POST body byte limits."""
        self._app = app

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        """Check POST body size while streaming, then replay or reject with 413."""
        if scope["type"] != "http" or scope["method"] != "POST":
            await self._app(scope, receive, send)
            return
        path = scope["path"].removeprefix(scope.get("root_path", ""))
        limit = MAX_SESSION_BODY_BYTES if path == "/session" else MAX_VIEWER_BODY_BYTES
        body = bytearray()
        while True:
            message = await receive()
            if message["type"] == "http.disconnect":
                return
            chunk = message.get("body", b"")
            if len(body) + len(chunk) > limit:
                detail = (
                    "Viewer launch request is too large; reopen the file card in Slack"
                    if path == "/session"
                    else "Viewer request is too large; shorten the SQL or filters and retry"
                )
                response = JSONResponse(
                    {"detail": detail},
                    status_code=413,
                    headers={"Cache-Control": "no-store"},
                )
                await response(scope, receive, send)
                return
            body.extend(chunk)
            if not message.get("more_body", False):
                break
        payload = bytes(body)
        delivered = False

        async def replay_body() -> Message:
            nonlocal delivered
            if delivered:
                return await receive()
            delivered = True
            return {"type": "http.request", "body": payload, "more_body": False}

        await self._app(scope, replay_body, send)
