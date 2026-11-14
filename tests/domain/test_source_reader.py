"""Check filename selection and explicit source-reader options."""

import pytest
from pydantic import TypeAdapter, ValidationError

from rowside.domain.source_reader import (
    CsvReader,
    FileReader,
    JsonReader,
    ParquetReader,
    XlsxReader,
    file_reader_from_filename,
)

READER_ADAPTER: TypeAdapter[FileReader] = TypeAdapter(FileReader)


@pytest.mark.parametrize(
    ("filename", "expected"),
    [
        ("orders.CSV", CsvReader()),
        ("orders.parquet", ParquetReader()),
        ("orders.JSON", JsonReader()),
        ("orders.jsonl", JsonReader(layout="newline_delimited")),
        ("orders.NDJSON", JsonReader(layout="newline_delimited")),
        ("orders.json.gz", None),
        ("orders.XLSX", XlsxReader()),
    ],
)
def test_filename_selects_the_reader_and_layout(filename: str, expected: FileReader | None) -> None:
    assert file_reader_from_filename(filename) == expected


@pytest.mark.parametrize(
    ("payload", "expected"),
    [
        ({"format": "csv"}, CsvReader()),
        ({"format": "json", "layout": "newline_delimited"}, JsonReader(layout="newline_delimited")),
        ({"format": "xlsx"}, XlsxReader()),
    ],
    ids=["csv", "json-lines", "xlsx"],
)
def test_valid_options_construct_the_requested_reader(payload: dict[str, str], expected: FileReader) -> None:
    assert READER_ADAPTER.validate_python(payload) == expected


@pytest.mark.parametrize(
    "payload",
    [
        {"format": "csv", "sheet_name": "Orders"},
        {"format": "xlsx", "sheet_name": "Orders"},
        {"format": "json", "layout": "unknown"},
    ],
    ids=["csv-extra-field", "xlsx-extra-field", "unknown-json-layout"],
)
def test_unrecognized_reader_options_are_rejected(payload: dict[str, str]) -> None:
    with pytest.raises(ValidationError):
        READER_ADAPTER.validate_python(payload)
