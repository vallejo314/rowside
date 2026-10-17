"""Check row request and positional row block contracts."""

import pytest
from pydantic import TypeAdapter, ValidationError

from slack_parquet_viewer.domain.row_block import RowBlock
from slack_parquet_viewer.domain.row_request import RowRequest, SortKey
from slack_parquet_viewer.domain.schema import Column
from slack_parquet_viewer.domain.source_reader import (
    CsvReader,
    FileReader,
    JsonReader,
    ParquetReader,
    file_reader_from_filename,
)


def test_row_request_can_have_no_user_sort() -> None:
    request = RowRequest(start_row=0, end_row=1)
    assert request.sorts == ()


def test_file_reader_selects_a_format_and_rejects_unrecognized_options() -> None:
    reader: TypeAdapter[FileReader] = TypeAdapter(FileReader)
    assert file_reader_from_filename("orders.CSV") == CsvReader()
    assert file_reader_from_filename("orders.parquet") == ParquetReader()
    assert file_reader_from_filename("orders.JSON") == JsonReader()
    assert file_reader_from_filename("orders.jsonl") == JsonReader(layout="newline_delimited")
    assert file_reader_from_filename("orders.NDJSON") == JsonReader(layout="newline_delimited")
    assert file_reader_from_filename("orders.json.gz") is None
    assert reader.validate_python({"format": "csv"}) == CsvReader()
    assert reader.validate_python({"format": "json", "layout": "newline_delimited"}) == JsonReader(
        layout="newline_delimited"
    )
    with pytest.raises(ValidationError):
        reader.validate_python({"format": "csv", "sheet_name": "Orders"})
    with pytest.raises(ValidationError):
        reader.validate_python({"format": "xlsx"})
    with pytest.raises(ValidationError):
        reader.validate_python({"format": "json", "layout": "unknown"})


def test_row_request_is_independent_of_dataset_columns() -> None:
    request = RowRequest(
        start_row=0,
        end_row=1,
        sorts=(SortKey(column="another_dataset_column", direction="asc"),),
    )
    assert request.sorts[0].column == "another_dataset_column"


def test_row_block_keeps_duplicate_column_names_positionally() -> None:
    columns = (Column(name="value", data_type="BIGINT"), Column(name="value", data_type="BIGINT"))
    block = RowBlock(columns=columns, rows=((1, 2),), start_row=0, end_of_result=True)
    payload = block.model_dump(mode="json")
    assert [column["name"] for column in payload["columns"]] == ["value", "value"]
    assert payload["rows"] == [[1, 2]]

    with pytest.raises(ValidationError):
        RowBlock(columns=columns, rows=((1,),), start_row=0, end_of_result=True)
