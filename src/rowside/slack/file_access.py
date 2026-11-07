"""Check a Slack user's file access before a click or download."""

import logging
from collections.abc import Awaitable, Callable, Mapping
from dataclasses import dataclass, field
from typing import NoReturn

from aiohttp import ClientError, ClientResponse
from pydantic import BaseModel, Field, ValidationError
from slack_sdk.errors import SlackApiError
from slack_sdk.web.async_client import AsyncWebClient
from slack_sdk.web.async_slack_response import AsyncSlackResponse

from rowside.domain.authorized_file import AuthorizedSlackFile
from rowside.domain.file_info import MAX_PREVIEW_FILE_BYTES
from rowside.domain.source_reader import file_reader_from_filename
from rowside.domain.viewer_scope import ViewerScope
from rowside.domain.work_object_open import WorkObjectOpen
from rowside.slack.file_url import private_slack_file_target

type UserTokenLookup = Callable[[str, str], Awaitable[str | None]]
type UserClientFactory = Callable[[str], AsyncWebClient]

APP_FILE_REF_TYPE = "slack-file"
_REAUTH_ERRORS = {"invalid_auth", "missing_scope", "not_authed", "token_expired", "token_revoked"}
_ACCESS_DENIED_ERRORS = {
    "account_inactive",
    "access_denied",
    "file_deleted",
    "file_not_found",
    "no_permission",
    "not_in_channel",
    "not_visible",
    "team_access_not_granted",
}
_LOGGER = logging.getLogger(__name__)


class SlackFileAccessDenied(PermissionError):
    """Report a file that this Slack user could not access."""


class SlackUserReauthorizationRequired(PermissionError):
    """Report a user token that needs a fresh Slack authorization."""


class UnsupportedSlackFile(ValueError):
    """Report a visible Slack file outside the supported preview limits."""


class SlackFileLookupUnavailable(RuntimeError):
    """Report that Slack is unavailable or the SDK cannot read its response."""


@dataclass(frozen=True)
class AuthorizedSlackDownload:
    """Keep checked file metadata with its host-only private download URL."""

    file: AuthorizedSlackFile
    private_url: str = field(repr=False)


class _SlackIdentity(BaseModel):
    team_id: str = Field(min_length=1)
    user_id: str = Field(min_length=1)
    bot_id: str | None = None


class _SlackFile(BaseModel):
    id: str = Field(min_length=1)
    name: str = Field(min_length=1)
    size: int = Field(gt=0)
    file_access: str | None = None
    is_external: bool
    url_private_download: str = Field(min_length=1)


async def authorize_work_object_file(opened: WorkObjectOpen, client: AsyncWebClient) -> AuthorizedSlackFile:
    """Check the clicked file using a client configured with the requesting user's token.

    Args:
        opened: Context parsed from a signed Slack Work Object event.
        client: Slack SDK client configured with the requesting user's token on the API host.

    Returns:
        The user's workspace and file scope with bounded file metadata.

    Raises:
        SlackFileAccessDenied: If the token's user differs or Slack denies the file.
        SlackUserReauthorizationRequired: If the user's token is invalid or lacks scope.
        UnsupportedSlackFile: If the file is too large or has an unsupported format.
        SlackFileLookupUnavailable: If Slack is unavailable or the SDK cannot read its response.
    """
    if opened.entity_type != APP_FILE_REF_TYPE:
        _LOGGER.warning("viewer_file_access denied reason=entity_type")
        raise SlackFileAccessDenied("Slack file access denied")
    scope = ViewerScope(team_id=opened.team_id, user_id=opened.user_id, file_id=opened.entity_id)
    return (await authorize_viewer_file(scope, client)).file


async def authorize_viewer_file(scope: ViewerScope, client: AsyncWebClient) -> AuthorizedSlackDownload:
    """Require an exact team and user match, then return a validated download URL.

    Args:
        scope: User and file identity assigned to the viewer session.
        client: Slack client configured with that user's token.

    Returns:
        Checked file metadata and a host-only private download URL.

    Raises:
        SlackFileAccessDenied: If the token is a bot token, its team or user differs, or the file is not visible.
        SlackUserReauthorizationRequired: If the user's token is invalid or lacks scope.
        UnsupportedSlackFile: If the file is too large or has an unsupported format.
        SlackFileLookupUnavailable: If Slack is unavailable or the SDK cannot read its response.
    """
    try:
        auth_response = await client.auth_test()
    except SlackApiError as error:
        _raise_slack_lookup_error(error)
    except (AttributeError, ClientError, TimeoutError, ValueError):
        # The SDK can fail before returning a response whose body is not an object.
        raise SlackFileLookupUnavailable("Could not check Slack file access") from None
    try:
        identity = _SlackIdentity.model_validate(_response_data(auth_response))
    except ValidationError:
        _LOGGER.warning("viewer_file_access denied reason=identity_metadata")
        raise SlackFileAccessDenied("Slack file access denied") from None
    if identity.bot_id is not None or identity.team_id != scope.team_id or identity.user_id != scope.user_id:
        _LOGGER.warning("viewer_file_access denied reason=identity_mismatch")
        raise SlackFileAccessDenied("Slack file access denied")
    try:
        file_response = await client.files_info(file=scope.file_id)
    except SlackApiError as error:
        _raise_slack_lookup_error(error)
    except (AttributeError, ClientError, TimeoutError, ValueError):
        raise SlackFileLookupUnavailable("Could not check Slack file access") from None
    try:
        file = _SlackFile.model_validate(_response_data(file_response).get("file"))
    except ValidationError:
        raise UnsupportedSlackFile("Slack returned invalid file metadata") from None
    if file.id != scope.file_id or file.file_access not in (None, "visible"):
        _LOGGER.warning("viewer_file_access denied reason=file_metadata")
        raise SlackFileAccessDenied("Slack file access denied")
    if file.is_external or file.size > MAX_PREVIEW_FILE_BYTES:
        raise UnsupportedSlackFile("Slack file exceeds the preview limits")
    reader = file_reader_from_filename(file.name)
    if reader is None:
        raise UnsupportedSlackFile("Only Parquet, CSV, JSON, and XLSX files can be previewed")
    try:
        private_slack_file_target(file.url_private_download)
    except ValueError:
        raise UnsupportedSlackFile("Slack returned an invalid private file URL") from None
    return AuthorizedSlackDownload(
        file=AuthorizedSlackFile(scope=scope, filename=file.name, size_bytes=file.size, reader=reader),
        private_url=file.url_private_download,
    )


def _response_data(response: object) -> Mapping[str, object]:
    """Expose only object-shaped SDK data to metadata validation."""
    data = response.data if isinstance(response, AsyncSlackResponse) else response
    return data if isinstance(data, Mapping) else {}


def _raise_slack_lookup_error(error: SlackApiError) -> NoReturn:
    """Separate user-token repair, file denials, and Slack failures."""
    response = error.response
    if isinstance(response, ClientResponse):
        status = response.status
        raw_code = None
    else:
        status = response.status_code
        raw_code = _response_data(response).get("error")
    code = raw_code if isinstance(raw_code, str) else None
    if code in _REAUTH_ERRORS:
        raise SlackUserReauthorizationRequired("Slack user authorization is required") from None
    if status in (401, 403) or code in _ACCESS_DENIED_ERRORS:
        safe_code = code if code in _ACCESS_DENIED_ERRORS else "http_denied"
        _LOGGER.warning("viewer_file_access denied reason=slack_api code=%s", safe_code)
        raise SlackFileAccessDenied("Slack file access denied") from None
    raise SlackFileLookupUnavailable("Could not check Slack file access") from None
