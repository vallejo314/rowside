"""File Work Object details presenter (`present_file_details`, `present_checked_file_details`).

Validates the clicked file card, authorizes the requesting user's file access,
issues a one-time launch ticket, and calls Slack's `entity.presentDetails`.
"""

from collections.abc import Mapping

from slack_sdk.signature import SignatureVerifier
from slack_sdk.web.async_client import AsyncWebClient

from rowside.auth.viewer_sessions import ViewerSessions
from rowside.domain.work_object_open import WorkObjectOpen
from rowside.slack.file_launch import AuthorizedFileLaunch, issue_file_launch
from rowside.slack.work_object_details import file_details_metadata, require_file_card
from rowside.slack.work_object_open import parse_verified_work_object_open


async def present_file_details(
    body: bytes,
    headers: Mapping[str, str],
    *,
    verifier: SignatureVerifier,
    user_client: AsyncWebClient,
    bot_client: AsyncWebClient,
    sessions: ViewerSessions,
    viewer_origin: str,
) -> AuthorizedFileLaunch:
    """Verify a raw Slack event, authorize the file, and present its per-user embed URL.

    Verifies `body` and `headers` via `parse_verified_work_object_open`, then
    delegates to `present_checked_file_details`. `viewer_origin` is validated
    for HTTPS structure only, not public reachability.

    Raises:
        UntrustedSlackRequestError: If Slack's signature or timestamp is invalid.
        InvalidWorkObjectEventError: If the signed payload is not a supported open event.
        InvalidFileCardError: If the clicked card does not match this app's file card.
        ValueError: If `viewer_origin` is invalid.
        SlackFileAccessDeniedError: If the user cannot access the file.
        SlackUserReauthorizationRequiredError: If the user token needs re-auth.
        UnsupportedSlackFileError: If the file is external, oversized, or unsupported.
        SlackFileLookupUnavailableError: If Slack cannot verify file access right now.
        ViewerCapacityError: If the launch store is at capacity.
        SlackApiError: If Slack rejects `entity.presentDetails`.
    """
    opened = parse_verified_work_object_open(body, headers, verifier)
    return await present_checked_file_details(
        opened,
        user_client=user_client,
        bot_client=bot_client,
        sessions=sessions,
        viewer_origin=viewer_origin,
    )


async def present_checked_file_details(
    opened: WorkObjectOpen,
    *,
    user_client: AsyncWebClient,
    bot_client: AsyncWebClient,
    sessions: ViewerSessions,
    viewer_origin: str,
) -> AuthorizedFileLaunch:
    """Validate the file card, issue a launch ticket, and call `entity.presentDetails`.

    Caller must have already verified Slack's HTTP signature for `opened`.
    Validates the clicked card with `require_file_card` before issuing the
    ticket via `issue_file_launch` (propagating its authorization and capacity
    errors).

    Raises:
        InvalidFileCardError: If `opened` does not match this app's file card.
        ValueError: If `viewer_origin` is invalid.
        SlackApiError: If Slack rejects `entity.presentDetails`.
    """
    require_file_card(opened, viewer_origin)
    launch = await issue_file_launch(opened, user_client=user_client, sessions=sessions)
    metadata = file_details_metadata(launch.opened, launch.file, viewer_origin, launch.ticket)
    await bot_client.api_call(
        "entity.presentDetails",
        json={"trigger_id": launch.opened.trigger_id, "metadata": metadata},
    )
    return launch
