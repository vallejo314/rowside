"""Expose private metadata using an API-derived viewer identity."""

from collections.abc import Callable
from typing import Annotated

from fastapi import APIRouter, Depends, HTTPException, Response

from slack_parquet_viewer.domain.saved_view import (
    DeletedView,
    DeleteViewRequest,
    Preferences,
    PreferenceUpdate,
    SavedView,
    SaveViewRequest,
    ViewerStoredState,
)
from slack_parquet_viewer.domain.viewer_scope import ViewerScope
from slack_parquet_viewer.viewer_state.store import StateCapacityError, StateConflict, StateNotFound, ViewerStateStore


def create_state_router(
    store: ViewerStateStore, scope_for_request: Callable[..., ViewerScope], *, prefix: str = ""
) -> APIRouter:
    """Bind saved records to an authenticated scope or the fixed local demo."""
    router = APIRouter(prefix=prefix, tags=["viewer-state"])

    @router.get("/state")
    async def load_state(
        scope: Annotated[ViewerScope, Depends(scope_for_request)], response: Response
    ) -> ViewerStoredState:
        """Read only the current user's preferences and current-file views."""
        response.headers["Cache-Control"] = "no-store"
        return await store.load(scope)

    @router.post("/views")
    async def save_view(
        request: SaveViewRequest, scope: Annotated[ViewerScope, Depends(scope_for_request)], response: Response
    ) -> SavedView:
        """Save a private definition without granting anyone source access."""
        response.headers["Cache-Control"] = "no-store"
        try:
            return await store.save_view(scope, request)
        except StateNotFound as error:
            raise HTTPException(status_code=404, detail=str(error)) from error
        except (StateConflict, StateCapacityError) as error:
            raise HTTPException(status_code=409, detail=str(error)) from error
        except ValueError as error:
            raise HTTPException(status_code=422, detail=str(error)) from error

    @router.post("/views/delete")
    async def delete_view(
        request: DeleteViewRequest, scope: Annotated[ViewerScope, Depends(scope_for_request)], response: Response
    ) -> DeletedView:
        """Delete the current user's matching saved-view revision."""
        response.headers["Cache-Control"] = "no-store"
        try:
            return DeletedView(id=await store.delete_view(scope, request))
        except StateNotFound as error:
            raise HTTPException(status_code=404, detail=str(error)) from error
        except StateConflict as error:
            raise HTTPException(status_code=409, detail=str(error)) from error

    @router.post("/preferences")
    async def save_preferences(
        request: PreferenceUpdate, scope: Annotated[ViewerScope, Depends(scope_for_request)], response: Response
    ) -> Preferences:
        """Apply a preference update only to the session's user and workspace."""
        response.headers["Cache-Control"] = "no-store"
        try:
            return await store.save_preferences(scope, request)
        except StateConflict as error:
            raise HTTPException(status_code=409, detail=str(error)) from error

    return router
