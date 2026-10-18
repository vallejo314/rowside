"""Issue a viewer ticket after verifying the Slack event and file access."""

from collections.abc import Mapping
from dataclasses import dataclass, field

from slack_sdk.signature import SignatureVerifier
from slack_sdk.web.async_client import AsyncWebClient

from slack_parquet_viewer.auth.viewer_sessions import ViewerSessions
from slack_parquet_viewer.domain.authorized_file import AuthorizedSlackFile
from slack_parquet_viewer.domain.viewer_launch import SlackThread, ViewerLaunchContext
from slack_parquet_viewer.domain.work_object_open import WorkObjectOpen
from slack_parquet_viewer.slack.file_access import authorize_work_object_file
from slack_parquet_viewer.slack.work_object_open import parse_verified_work_object_open


@dataclass(frozen=True)
class AuthorizedFileLaunch:
    """Pair one verified click, checked file, and private launch ticket."""

    opened: WorkObjectOpen
    file: AuthorizedSlackFile
    ticket: str = field(repr=False)


async def issue_verified_file_launch(
    body: bytes,
    headers: Mapping[str, str],
    *,
    verifier: SignatureVerifier,
    user_client: AsyncWebClient,
    sessions: ViewerSessions,
) -> AuthorizedFileLaunch:
    """Verify the signed Slack event, check file access, then issue a ticket.

    Args:
        body: Raw Slack event body, unchanged before signature verification.
        headers: Slack event request headers.
        verifier: SDK verifier configured with the app signing secret.
        user_client: SDK client configured with the requesting user's stored token.
        sessions: Launch store configured with a separate viewer signing key.

    Returns:
        Verified click, checked file, and one-time launch ticket.

    Raises:
        UntrustedSlackRequest: If Slack did not sign the request.
        InvalidWorkObjectEvent: If the signed body is not a supported open event.
        SlackFileAccessDenied: If the user token does not see the file.
        UnsupportedSlackFile: If the file is too large or its format is unsupported.
        SlackFileLookupUnavailable: If Slack cannot check the file right now.
        ViewerCapacityError: If the launch cache is full.
    """
    opened = parse_verified_work_object_open(body, headers, verifier)
    return await issue_file_launch(opened, user_client=user_client, sessions=sessions)


async def issue_file_launch(
    opened: WorkObjectOpen, *, user_client: AsyncWebClient, sessions: ViewerSessions
) -> AuthorizedFileLaunch:
    """Issue a ticket after the caller has verified this Slack event.

    Raises:
        SlackFileAccessDenied: If the user token does not see the file.
        UnsupportedSlackFile: If the file is too large or its format is unsupported.
        SlackFileLookupUnavailable: If Slack cannot check the file right now.
        ViewerCapacityError: If the launch cache is full.
    """
    file = await authorize_work_object_file(opened, user_client)
    thread = (
        SlackThread(channel_id=opened.channel_id, thread_ts=opened.thread_ts or opened.message_ts)
        if opened.channel_id and opened.message_ts
        else None
    )
    return AuthorizedFileLaunch(
        opened=opened, file=file, ticket=sessions.issue_launch(file.scope, ViewerLaunchContext(thread=thread))
    )
