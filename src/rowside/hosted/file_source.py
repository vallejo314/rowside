"""Prepare one authorized Slack file for an isolated worker."""

import logging
import secrets
from dataclasses import dataclass, field
from pathlib import Path
from typing import Protocol

from slack_sdk.web.async_client import AsyncWebClient

from rowside.domain.source_reader import FileReader
from rowside.domain.viewer_scope import ViewerScope
from rowside.hosted.models import ViewerSourceInfo
from rowside.slack.file_access import UserClientFactory, UserTokenLookup, authorize_viewer_file
from rowside.slack.file_download import download_slack_file_async

_LOGGER = logging.getLogger(__name__)


class SlackFileDownload(Protocol):
    """Accept an authorized private URL and write one complete local file."""

    async def __call__(self, url: str, destination: Path, *, token: str, size_bytes: int, reader: FileReader) -> Path:
        """Download the checked file to the supplied host-owned path."""
        ...


class MissingSlackUserTokenError(PermissionError):
    """Report a viewer whose Slack user authorization is missing."""


@dataclass(frozen=True)
class PreparedSlackFile:
    """Keep checked file metadata with its private worker-mount path."""

    scope: ViewerScope
    filename: str
    size_bytes: int
    reader: FileReader
    path: Path = field(repr=False)

    @property
    def source_key(self) -> str:
        """Identify this copy to the supervisor without exposing its storage layout."""
        return self.path.parent.name

    @property
    def metadata(self) -> ViewerSourceInfo:
        """Return the source details that may leave the private-file boundary."""
        return ViewerSourceInfo(filename=self.filename, size_bytes=self.size_bytes, reader=self.reader)

    def remove(self) -> None:
        """Delete the private copy after its worker has stopped."""
        self.path.unlink(missing_ok=True)
        try:
            self.path.parent.rmdir()
        except FileNotFoundError:
            pass

    def discard_after_failure(self) -> None:
        """Try to remove an unowned copy without replacing the original failure.

        The supervisor's orphan reaper can retry files left by a cleanup error.
        """
        try:
            self.remove()
        except OSError:
            _LOGGER.warning("Could not remove unowned private source", exc_info=True)


class SlackFilePreparer:
    """Recheck a viewer's Slack access before writing a private source copy."""

    def __init__(
        self,
        root: Path,
        *,
        user_token_for: UserTokenLookup,
        user_client_factory: UserClientFactory = AsyncWebClient,
        download: SlackFileDownload = download_slack_file_async,
    ) -> None:
        """Keep the private root and injected Slack access clients."""
        self._root = root.resolve()
        self._user_token_for = user_token_for
        self._user_client_factory = user_client_factory
        self._download = download

    async def prepare(self, scope: ViewerScope) -> PreparedSlackFile:
        """Check user/file identity, then download a bounded private copy.

        Args:
            scope: Viewer-session scope assigned after the Slack click.

        Returns:
            File metadata and the host-only path for a worker mount.

        Raises:
            MissingSlackUserTokenError: If the user has no stored OAuth grant.
            SlackFileAccessDeniedError: If the token or file is no longer visible.
            UnsupportedSlackFileError: If the file is outside the preview limits.
            SlackFileDownloadError: If the private transfer is incomplete.
        """
        token = await self._user_token_for(scope.team_id, scope.user_id)
        if token is None:
            raise MissingSlackUserTokenError("Slack user authorization is required")
        source = await authorize_viewer_file(scope, self._user_client_factory(token))
        self._root.mkdir(mode=0o700, parents=True, exist_ok=True)
        directory = self._root / secrets.token_hex(16)
        directory.mkdir(mode=0o700)
        destination = directory / "source"
        prepared = PreparedSlackFile(
            scope=scope,
            filename=source.file.filename,
            size_bytes=source.file.size_bytes,
            reader=source.file.reader,
            path=destination,
        )
        try:
            await self._download(
                source.private_url,
                destination,
                token=token,
                size_bytes=source.file.size_bytes,
                reader=source.file.reader,
            )
        except BaseException:
            prepared.discard_after_failure()
            raise
        return prepared
