"""Verified file-launch ticket helpers (`AuthorizedFileLaunch`, `issue_verified_file_launch`, `issue_file_launch`).

Pairs Slack Work Object signature/payload verification and per-user file access
checks with one-time `ViewerSessions` launch ticket issuance.
"""

from collections.abc import Mapping
from dataclasses import dataclass, field

from slack_sdk.signature import SignatureVerifier
from slack_sdk.web.async_client import AsyncWebClient

from rowside.auth.viewer_sessions import ViewerSessions
from rowside.domain.authorized_file import AuthorizedSlackFile
from rowside.domain.work_object_open import WorkObjectOpen
from rowside.slack.file_access import authorize_work_object_file
from rowside.slack.work_object_open import parse_verified_work_object_open


@dataclass(frozen=True)
class AuthorizedFileLaunch:
    """Verified Work Object click, authorized file metadata, and one-time launch ticket (`repr=False`)."""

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
    """Verify raw Slack event bytes, authorize file access, and issue a one-time launch ticket.

    Verifies `body` and `headers` via `parse_verified_work_object_open`, then
    delegates to `issue_file_launch`.

    Raises:
        UntrustedSlackRequestError: If Slack's signature or timestamp is invalid.
        InvalidWorkObjectEventError: If the signed payload is not a supported open event.
        SlackFileAccessDeniedError: If the user token cannot access the file.
        SlackUserReauthorizationRequiredError: If the user token needs re-auth.
        UnsupportedSlackFileError: If the file is external, oversized, or unsupported.
        SlackFileLookupUnavailableError: If Slack cannot verify file access right now.
        ViewerCapacityError: If the launch session store is at capacity.
    """
    opened = parse_verified_work_object_open(body, headers, verifier)
    return await issue_file_launch(opened, user_client=user_client, sessions=sessions)


async def issue_file_launch(
    opened: WorkObjectOpen, *, user_client: AsyncWebClient, sessions: ViewerSessions
) -> AuthorizedFileLaunch:
    """Authorize `opened` via `user_client` and issue a one-time launch ticket from `sessions`.

    Caller must have already verified Slack's HTTP signature for `opened`.

    Raises:
        SlackFileAccessDeniedError: If the user token cannot access the file.
        SlackUserReauthorizationRequiredError: If the user token needs re-auth.
        UnsupportedSlackFileError: If the file is external, oversized, or unsupported.
        SlackFileLookupUnavailableError: If Slack cannot verify file access right now.
        ViewerCapacityError: If the launch session store is at capacity.
    """
    file = await authorize_work_object_file(opened, user_client)
    return AuthorizedFileLaunch(
        opened=opened, file=file, ticket=sessions.issue_launch(file.scope, opened.launch_context())
    )
