"""Per-user Slack file authorization helpers (`authorize_work_object_file`, `authorize_viewer_file`).

Verifies that a Slack user OAuth token matches the requesting actor and can see
an eligible non-external preview file before returning bounded metadata and the
host-only private download URL.
"""

import logging
from collections.abc import Awaitable, Callable
from dataclasses import dataclass, field
from typing import NoReturn

from aiohttp import ClientError, ClientResponse
from pydantic import BaseModel, Field, ValidationError
from slack_sdk.errors import SlackApiError
from slack_sdk.web.async_client import AsyncWebClient

from rowside.domain.authorized_file import AuthorizedSlackFile
from rowside.domain.file_info import MAX_PREVIEW_FILE_BYTES
from rowside.domain.source_reader import file_reader_from_filename
from rowside.domain.viewer_scope import ViewerScope
from rowside.domain.work_object_open import WorkObjectOpen
from rowside.slack.file_url import private_slack_file_target
from rowside.slack.responses import error_code, response_data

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


class SlackFileAccessDeniedError(PermissionError):
    """Raised when the token's actor mismatches or Slack denies access to the file."""


class SlackUserReauthorizationRequiredError(PermissionError):
    """Raised when the user's Slack token is invalid, expired, revoked, or missing scope."""


class UnsupportedSlackFileError(ValueError):
    """Raised when a visible Slack file is external, oversized, malformed, or an unsupported format."""


class SlackFileLookupUnavailableError(RuntimeError):
    """Raised when Slack is unreachable or returns a non-auth, non-permission API failure."""


@dataclass(frozen=True)
class AuthorizedSlackDownload:
    """Validated Slack file metadata paired with its host-only private download URL (`repr=False`)."""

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
    """Authorize the file referenced by `opened` using `client` configured with that user's token.

    Rejects entity types other than `APP_FILE_REF_TYPE` before delegating to
    `authorize_viewer_file`, returning only `AuthorizedSlackFile` without the
    private download URL.

    Raises:
        SlackFileAccessDeniedError: If `opened.entity_type` is wrong, the token
            is a bot token or mismatches the actor, or Slack denies the file.
        SlackUserReauthorizationRequiredError: If the user's token needs re-auth.
        UnsupportedSlackFileError: If the file is external, oversized, invalid,
            or has an unsupported extension.
        SlackFileLookupUnavailableError: If Slack is unavailable or fails
            unexpectedly.
    """
    if opened.entity_type != APP_FILE_REF_TYPE:
        _LOGGER.warning("viewer_file_access denied reason=entity_type")
        raise SlackFileAccessDeniedError("Slack file access denied")
    scope = ViewerScope(team_id=opened.team_id, user_id=opened.user_id, file_id=opened.entity_id)
    return (await authorize_viewer_file(scope, client)).file


async def authorize_viewer_file(scope: ViewerScope, client: AsyncWebClient) -> AuthorizedSlackDownload:
    """Verify actor identity via `auth.test`, then check file visibility and limits via `files.info`.

    Requires a non-bot token whose `team_id` and `user_id` match `scope`, a
    visible non-external file with `size` in `(0, MAX_PREVIEW_FILE_BYTES]`, a
    supported format (`.parquet`, `.csv`, `.json`, `.jsonl`, `.ndjson`, or
    `.xlsx`), and a valid `https://files.slack.com/` `url_private_download`.

    Raises:
        SlackFileAccessDeniedError: If `client` uses a bot token, mismatches
            `scope`, returns malformed identity data, or Slack denies the file.
        SlackUserReauthorizationRequiredError: If Slack reports an auth or
            scope error on the user token.
        UnsupportedSlackFileError: If file metadata is malformed, external,
            oversized, unsupported, or has an invalid private download URL.
        SlackFileLookupUnavailableError: If Slack is unavailable or fails
            outside auth and permission errors.
    """
    try:
        auth_response = await client.auth_test()
    except SlackApiError as error:
        _raise_slack_lookup_error(error)
    except (AttributeError, ClientError, TimeoutError, ValueError):
        # The SDK can fail before returning a response whose body is not an object.
        raise SlackFileLookupUnavailableError("Could not check Slack file access") from None
    _require_viewer_identity(scope, auth_response)
    try:
        file_response = await client.files_info(file=scope.file_id)
    except SlackApiError as error:
        _raise_slack_lookup_error(error)
    except (AttributeError, ClientError, TimeoutError, ValueError):
        raise SlackFileLookupUnavailableError("Could not check Slack file access") from None
    return _validate_file_download(scope, file_response)


def _require_viewer_identity(scope: ViewerScope, response: object) -> None:
    """Reject bot tokens and identities outside the assigned viewer scope."""
    try:
        identity = _SlackIdentity.model_validate(response_data(response))
    except ValidationError:
        _LOGGER.warning("viewer_file_access denied reason=identity_metadata")
        raise SlackFileAccessDeniedError("Slack file access denied") from None
    if identity.bot_id is not None or identity.team_id != scope.team_id or identity.user_id != scope.user_id:
        _LOGGER.warning("viewer_file_access denied reason=identity_mismatch")
        raise SlackFileAccessDeniedError("Slack file access denied")


def _validate_file_download(scope: ViewerScope, response: object) -> AuthorizedSlackDownload:
    """Check file metadata and the private URL before allowing a host download."""
    try:
        file = _SlackFile.model_validate(response_data(response).get("file"))
    except ValidationError:
        raise UnsupportedSlackFileError("Slack returned invalid file metadata") from None
    if file.id != scope.file_id or file.file_access not in (None, "visible"):
        _LOGGER.warning("viewer_file_access denied reason=file_metadata")
        raise SlackFileAccessDeniedError("Slack file access denied")
    if file.is_external or file.size > MAX_PREVIEW_FILE_BYTES:
        raise UnsupportedSlackFileError("Slack file exceeds the preview limits")
    reader = file_reader_from_filename(file.name)
    if reader is None:
        raise UnsupportedSlackFileError("Only Parquet, CSV, JSON, and XLSX files can be previewed")
    try:
        private_slack_file_target(file.url_private_download)
    except ValueError:
        raise UnsupportedSlackFileError("Slack returned an invalid private file URL") from None
    return AuthorizedSlackDownload(
        file=AuthorizedSlackFile(scope=scope, filename=file.name, size_bytes=file.size, reader=reader),
        private_url=file.url_private_download,
    )


def _raise_slack_lookup_error(error: SlackApiError) -> NoReturn:
    """Separate user-token repair, file denials, and Slack failures."""
    response = error.response
    if isinstance(response, ClientResponse):
        status = response.status
    else:
        status = response.status_code
    code = error_code(response)
    if code in _REAUTH_ERRORS:
        raise SlackUserReauthorizationRequiredError("Slack user authorization is required") from None
    if status in (401, 403) or code in _ACCESS_DENIED_ERRORS:
        safe_code = code if code in _ACCESS_DENIED_ERRORS else "http_denied"
        _LOGGER.warning("viewer_file_access denied reason=slack_api code=%s", safe_code)
        raise SlackFileAccessDeniedError("Slack file access denied") from None
    raise SlackFileLookupUnavailableError("Could not check Slack file access") from None
