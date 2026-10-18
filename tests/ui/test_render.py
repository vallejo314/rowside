"""Meaningful boundary checks for Slack's native preview limits."""

import pytest
from pydantic import ValidationError

from slack_parquet_viewer.domain.file_info import FileInfo
from slack_parquet_viewer.domain.query_result import QueryResult
from slack_parquet_viewer.domain.schema import Column
from slack_parquet_viewer.ui.preview import render_preview


def test_preview_obeys_slack_table_limits_and_labels_scope() -> None:
    file_info, result = inspection(30, 100)
    payload = render_preview(file_info, result)
    rows = table(payload)["rows"]
    assert isinstance(rows, list)
    assert len(rows) <= 51  # header plus at most 50 data rows
    assert all(len(row) == 10 for row in rows)
    assert sum(len(str(cell["text"])) for row in rows for cell in row) <= 19_000
    assert "affect only these rows" in str(payload["text"])
    assert "Parquet preview" in str(payload["text"])


def test_empty_file_has_schema_but_no_invented_row() -> None:
    file_info, result = inspection(2, 0)
    payload = render_preview(file_info, result)
    blocks = payload["blocks"]
    assert isinstance(blocks, list)
    assert all(block["type"] != "data_table" for block in blocks)
    assert "No rows to show" in str(blocks[2])
    assert "Schema (2 columns)" in str(blocks[3])


def test_selected_columns_preserve_order() -> None:
    file_info, result = inspection(3, 1)
    payload = render_preview(file_info, result, selected_columns=(2, 0))
    rows = table(payload)["rows"]
    assert isinstance(rows, list)
    header = rows[0]
    assert [cell["text"] for cell in header] == ["c2", "c0"]


def test_large_integer_stays_text_to_preserve_precision() -> None:
    column = Column(name="id", data_type="BIGINT")
    file_info = FileInfo(
        filename="ids.parquet",
        size_bytes=1,
        columns=(column,),
    )
    result = QueryResult(columns=(column,), rows=((2**53,),))
    rows = table(render_preview(file_info, result))["rows"]
    assert isinstance(rows, list)
    assert rows[1][0] == {"type": "raw_text", "text": str(2**53)}


def test_blank_value_has_nonempty_slack_cell_text() -> None:
    column = Column(name="note", data_type="VARCHAR")
    file_info = FileInfo(filename="notes.parquet", size_bytes=1, columns=(column,))
    result = QueryResult(columns=(column,), rows=(("",),))
    rows = table(render_preview(file_info, result))["rows"]
    assert isinstance(rows, list)
    text = rows[1][0]["text"]
    assert isinstance(text, str) and text
    assert text.strip() == ""


def test_row_width_is_validated() -> None:
    with pytest.raises(ValidationError):
        QueryResult(columns=(Column(name="id", data_type="INT"),), rows=((),))


def test_schema_stays_within_section_limit_and_escapes_markup() -> None:
    file_info = FileInfo(
        filename="bad\n<name>.parquet",
        size_bytes=1,
        columns=tuple(Column(name=f"column_{i}_`<&" + "x" * 100, data_type="VARCHAR") for i in range(100)),
    )
    payload = render_preview(file_info, QueryResult(columns=(), rows=()))
    blocks = payload["blocks"]
    assert isinstance(blocks, list)
    schema = blocks[-1]["text"]["text"]
    assert len(schema) <= 2_800
    assert "&lt;&amp;" in schema
    assert "more columns" in schema
    assert "\n&lt;name&gt;" not in str(payload["text"])


def test_file_schema_and_query_projection_have_distinct_columns() -> None:
    full_schema = (
        Column(name="id", data_type="BIGINT"),
        Column(name="status", data_type="VARCHAR"),
        Column(name="amount", data_type="DECIMAL"),
    )
    file_info = FileInfo(filename="orders.parquet", size_bytes=500, row_count=1_000, columns=full_schema)
    result = QueryResult(columns=(full_schema[1],), rows=(("ready",),))
    payload = render_preview(file_info, result)
    rows = table(payload)["rows"]
    assert isinstance(rows, list)
    header = rows[0]
    assert [cell["text"] for cell in header] == ["status"]
    blocks = payload["blocks"]
    assert isinstance(blocks, list)
    assert "Schema (3 columns)" in str(blocks[-1])
    assert "1,000 rows in file" in str(blocks[0])


def inspection(columns: int, rows: int) -> tuple[FileInfo, QueryResult]:
    schema = tuple(Column(name=f"c{i}", data_type="VARCHAR") for i in range(columns))
    file_info = FileInfo(
        filename="test.parquet",
        size_bytes=100,
        row_count=rows,
        columns=schema,
    )
    query_result = QueryResult(
        columns=schema,
        rows=tuple(tuple("x" * 200 for _ in range(columns)) for _ in range(rows)),
    )
    return file_info, query_result


def table(payload: dict[str, object]) -> dict[str, object]:
    blocks = payload["blocks"]
    assert isinstance(blocks, list)
    result = next(block for block in blocks if block["type"] == "data_table")
    assert isinstance(result, dict)
    return result
