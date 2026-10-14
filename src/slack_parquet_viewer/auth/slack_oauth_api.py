"""Mount Bolt's OAuth flow in the FastAPI service."""

from fastapi import APIRouter, HTTPException, Query, Request, Response
from fastapi.responses import PlainTextResponse
from slack_bolt.adapter.starlette.async_handler import to_async_bolt_request, to_starlette_response

from slack_parquet_viewer.auth.bolt_oauth import BoltUserOAuth
from slack_parquet_viewer.auth.bolt_state_store import OAuthStateCapacityError


def create_slack_oauth_router(oauth: BoltUserOAuth) -> APIRouter:
    """Expose Bolt's installation and callback routes through FastAPI."""
    router = APIRouter(tags=["slack-auth"])

    @router.get(oauth.flow.install_path)
    async def install(
        request: Request, team: str = Query(min_length=3, max_length=32, pattern=r"^T[A-Z0-9]+$")
    ) -> Response:
        """Let Bolt issue browser-bound OAuth state and redirect to Slack."""
        if request.query_params.getlist("team") != [team]:
            raise HTTPException(status_code=400, detail="One Slack team ID is required")
        try:
            result = await oauth.flow.handle_installation(to_async_bolt_request(request, await request.body()))
        except OAuthStateCapacityError as error:
            raise HTTPException(
                status_code=503,
                detail="Slack authorization capacity reached; retry",
                headers={"Retry-After": "1", "Cache-Control": "no-store"},
            ) from error
        response = to_starlette_response(result)
        response.headers["Cache-Control"] = "no-store"
        response.headers["Referrer-Policy"] = "no-referrer"
        return response

    @router.get(oauth.flow.redirect_uri_path)
    async def callback(request: Request) -> Response:
        """Let Bolt verify state, exchange the code, and store the grant."""
        result = await oauth.flow.handle_callback(to_async_bolt_request(request, await request.body()))
        response = to_starlette_response(result)
        response.headers["Cache-Control"] = "no-store"
        response.headers["Referrer-Policy"] = "no-referrer"
        return response

    @router.get("/slack/auth/complete")
    async def complete() -> PlainTextResponse:
        """Tell the user to reopen the Slack file card after authorization."""
        return PlainTextResponse(
            "Slack authorization completed for this account. Return to Slack and reopen the file card.",
            headers={"Cache-Control": "no-store", "Referrer-Policy": "no-referrer"},
        )

    return router
