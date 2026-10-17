"""Check one-time CSV links and bounded pending downloads."""

import pytest

from slack_parquet_viewer.domain.csv_download import (
    CsvDownloadCapacityError,
    CsvDownloadTickets,
    InvalidCsvDownload,
)


def test_csv_download_is_single_use_and_keeps_utf8_bytes() -> None:
    downloads = CsvDownloadTickets()
    ticket = downloads.issue("name\r\nCafé\r\n")

    assert downloads.consume(ticket) == "name\r\nCafé\r\n".encode()
    with pytest.raises(InvalidCsvDownload):
        downloads.consume(ticket)
    with pytest.raises(InvalidCsvDownload):
        downloads.consume("bad-ticket")


def test_csv_download_expires_and_frees_capacity() -> None:
    now = [0.0]
    downloads = CsvDownloadTickets(ttl_seconds=2, max_pending=1, clock=lambda: now[0])
    expired = downloads.issue("first")
    with pytest.raises(CsvDownloadCapacityError):
        downloads.issue("second")

    now[0] = 2.0
    fresh = downloads.issue("second")
    with pytest.raises(InvalidCsvDownload):
        downloads.consume(expired)
    assert downloads.consume(fresh) == b"second"
