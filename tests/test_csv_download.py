"""Check one-time CSV links and bounded pending downloads."""

import pytest

from slack_parquet_viewer.domain.csv_download import (
    CsvDownloadCapacityError,
    CsvDownloadTickets,
    CsvExportSuperseded,
    InvalidCsvDownload,
)
from slack_parquet_viewer.domain.viewer_scope import ViewerScope


def test_csv_download_is_single_use_and_keeps_utf8_bytes() -> None:
    downloads = CsvDownloadTickets()
    attempt = downloads.begin_export(None)
    ticket = downloads.issue("name\r\nCafé\r\n", result_id="a" * 32, scope=None, attempt=attempt)
    downloads.cancel_export(None, attempt)

    assert downloads.consume(ticket) == ("a" * 32, "name\r\nCafé\r\n".encode())
    with pytest.raises(InvalidCsvDownload):
        downloads.consume(ticket)
    with pytest.raises(InvalidCsvDownload):
        downloads.consume("bad-ticket")


def test_csv_download_expires_and_frees_capacity() -> None:
    now = [0.0]
    downloads = CsvDownloadTickets(ttl_seconds=2, max_pending=1, clock=lambda: now[0])
    other_scope = ViewerScope(team_id="T1", user_id="U2", file_id="F1")
    first_attempt = downloads.begin_export(None)
    expired = downloads.issue("first", result_id="a" * 32, scope=None, attempt=first_attempt)
    downloads.cancel_export(None, first_attempt)
    second_attempt = downloads.begin_export(other_scope)
    with pytest.raises(CsvDownloadCapacityError):
        downloads.issue("second", result_id="b" * 32, scope=other_scope, attempt=second_attempt)
    downloads.cancel_export(other_scope, second_attempt)

    now[0] = 2.0
    fresh_attempt = downloads.begin_export(other_scope)
    fresh = downloads.issue("second", result_id="b" * 32, scope=other_scope, attempt=fresh_attempt)
    downloads.cancel_export(other_scope, fresh_attempt)
    with pytest.raises(InvalidCsvDownload):
        downloads.consume(expired)
    assert downloads.consume(fresh) == ("b" * 32, b"second")


def test_csv_download_replaces_old_result_link_and_revokes_one_scope() -> None:
    downloads = CsvDownloadTickets()
    first_scope = ViewerScope(team_id="T1", user_id="U1", file_id="F1")
    second_scope = ViewerScope(team_id="T1", user_id="U2", file_id="F1")
    old_attempt = downloads.begin_export(first_scope)
    old = downloads.issue("old", result_id="a" * 32, scope=first_scope, attempt=old_attempt)
    downloads.cancel_export(first_scope, old_attempt)
    latest_attempt = downloads.begin_export(first_scope)
    latest = downloads.issue("latest", result_id="a" * 32, scope=first_scope, attempt=latest_attempt)
    downloads.cancel_export(first_scope, latest_attempt)
    other_attempt = downloads.begin_export(second_scope)
    other = downloads.issue("other", result_id="b" * 32, scope=second_scope, attempt=other_attempt)
    downloads.cancel_export(second_scope, other_attempt)

    with pytest.raises(InvalidCsvDownload):
        downloads.consume(old)
    downloads.invalidate_scope(first_scope)
    with pytest.raises(InvalidCsvDownload):
        downloads.consume(latest)
    assert downloads.consume(other) == ("b" * 32, b"other")


def test_new_query_or_export_cannot_be_followed_by_an_older_export_link() -> None:
    downloads = CsvDownloadTickets()
    scope = ViewerScope(team_id="T1", user_id="U1", file_id="F1")
    old_attempt = downloads.begin_export(scope)
    downloads.invalidate_scope(scope)
    with pytest.raises(CsvExportSuperseded):
        downloads.issue("old", result_id="a" * 32, scope=scope, attempt=old_attempt)

    replaced_attempt = downloads.begin_export(scope)
    latest_attempt = downloads.begin_export(scope)
    with pytest.raises(CsvExportSuperseded):
        downloads.issue("replaced", result_id="a" * 32, scope=scope, attempt=replaced_attempt)
    latest = downloads.issue("latest", result_id="b" * 32, scope=scope, attempt=latest_attempt)
    assert downloads.consume(latest) == ("b" * 32, b"latest")
