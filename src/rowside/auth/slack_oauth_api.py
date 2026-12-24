"""FastAPI router factory for Slack OAuth install, callback, and completion routes.

`create_slack_oauth_router` mounts Bolt's install and callback handlers beside
the static `/slack/auth/complete` page and applies `oauth_response_headers()`
to Bolt responses and the completion page.
"""

from fastapi import APIRouter, HTTPException, Query, Request, Response
from fastapi.responses import PlainTextResponse
from slack_bolt.adapter.starlette.async_handler import to_async_bolt_request, to_starlette_response

from rowside.auth.bolt_oauth import BoltUserOAuth, oauth_response_headers
from rowside.auth.bolt_state_store import OAuthStateCapacityError


def create_slack_oauth_router(oauth: BoltUserOAuth) -> APIRouter:
    """Build FastAPI routes for Bolt's install, OAuth callback, and completion pages.

    - `GET <install_path>`: requires one `team` query param (`T[A-Z0-9]+`,
      3-32 chars). Duplicate `team` params raise HTTP 400 and malformed or
      missing values fail FastAPI validation with HTTP 422 (neither sets
      privacy headers). `OAuthStateCapacityError` raises HTTP 503 with
      `Retry-After: 1` and `Cache-Control: no-store`.
    - `GET <redirect_uri_path>`: delegates to Bolt's callback handler.
    - `GET /slack/auth/complete`: returns plain-text confirmation.

    Applies `oauth_response_headers()` (`Cache-Control: no-store` and
    `Referrer-Policy: no-referrer`) to all Bolt responses (including OAuth
    callback failures) and `/slack/auth/complete`.
    """
    router = APIRouter(tags=["slack-auth"])

    @router.get(oauth.flow.install_path)
    async def install(
        request: Request, team: str = Query(min_length=3, max_length=32, pattern=r"^T[A-Z0-9]+$")
    ) -> Response:
        """Let Bolt issue browser-bound OAuth state and redirect to Slack."""
        if request.query_params.getlist("team") != [team]:
            raise HTTPException(status_code=400, detail="One Slack team ID is required")
        try:
            result = await oauth.flow.handle_installation(to_async_bolt_request(request, b""))
        except OAuthStateCapacityError as error:
            raise HTTPException(
                status_code=503,
                detail="Slack authorization capacity reached; retry",
                headers={"Retry-After": "1", "Cache-Control": "no-store"},
            ) from error
        response = to_starlette_response(result)
        response.headers.update(oauth_response_headers())
        return response

    @router.get(oauth.flow.redirect_uri_path)
    async def callback(request: Request) -> Response:
        """Let Bolt verify state, exchange the code, and store the grant."""
        result = await oauth.flow.handle_callback(to_async_bolt_request(request, b""))
        response = to_starlette_response(result)
        response.headers.update(oauth_response_headers())
        return response

    @router.get("/slack/auth/complete")
    async def complete() -> PlainTextResponse:
        """Tell the user to reopen the Slack file card after authorization."""
        return PlainTextResponse(
            "Slack authorization completed for this account. Return to Slack and reopen the file card.",
            headers=oauth_response_headers(),
        )

    return router
