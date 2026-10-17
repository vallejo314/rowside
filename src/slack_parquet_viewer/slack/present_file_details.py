"""Present an authorized file's Work Object embed to the clicking user."""

from collections.abc import Mapping

from slack_sdk.signature import SignatureVerifier
from slack_sdk.web.async_client import AsyncWebClient

from slack_parquet_viewer.auth.viewer_sessions import ViewerSessions
from slack_parquet_viewer.domain.work_object_open import WorkObjectOpen
from slack_parquet_viewer.slack.file_launch import AuthorizedFileLaunch, issue_file_launch
from slack_parquet_viewer.slack.work_object_details import file_details_metadata, require_file_card
from slack_parquet_viewer.slack.work_object_open import parse_verified_work_object_open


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
    """Check the Slack click and file before presenting a per-user embed URL.

    Args:
        body: Raw Slack request bytes.
        headers: Slack signature and timestamp headers.
        verifier: SDK verifier configured with the app signing secret.
        user_client: SDK client configured with the clicking user's token.
        bot_client: SDK client used to present Work Object details.
        sessions: One-time launch and viewer-session store.
        viewer_origin: HTTPS origin for Slack metadata URLs. This does not check
            public reachability or Slack app settings.

    Returns:
        The checked launch used to present this user's file.

    Raises:
        UntrustedSlackRequest: If Slack did not sign the event.
        SlackFileAccessDenied: If this user cannot access the file.
        UnsupportedSlackFile: If the file exceeds the preview limits or has an unsupported format.
        SlackApiError: If Slack rejects the details response.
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
    """Present details after the HTTP boundary verified the Slack event."""
    require_file_card(opened, viewer_origin)
    launch = await issue_file_launch(opened, user_client=user_client, sessions=sessions)
    metadata = file_details_metadata(launch.opened, launch.file, viewer_origin, launch.ticket)
    await bot_client.api_call(
        "entity.presentDetails",
        json={"trigger_id": launch.opened.trigger_id, "metadata": metadata},
    )
    return launch
