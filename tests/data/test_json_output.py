"""Preserve lexical JSON values while applying bounded indentation."""

import pytest

from rowside.data.json_output import format_json_record, quote_nonfinite_json_tokens
from rowside.domain.query_errors import RowBlockTooLargeError


@pytest.mark.parametrize(
    ("source", "expected"),
    [
        (
            '{"x":1e+003,"zero":-0,"empty":[],"obj":{}}',
            '{\n    "x": 1e+003,\n    "zero": -0,\n    "empty": [],\n    "obj": {}\n}',
        ),
        (
            '{"x":[{},[],[true,false,null]]}',
            '{\n    "x": [\n        {},\n        [],\n        [\n'
            "            true,\n            false,\n            null\n        ]\n    ]\n}",
        ),
        (
            '{"x":"a\\"{}[],:\\\\雪","value":0.1234567890123456789}',
            '{\n    "x": "a\\"{}[],:\\\\雪",\n    "value": 0.1234567890123456789\n}',
        ),
    ],
)
def test_indentation_keeps_number_and_string_tokens(source: str, expected: str) -> None:
    assert format_json_record(source, max_bytes=4096) == expected


def test_indentation_budget_counts_utf8_and_inserted_whitespace() -> None:
    source = '{"x":"雪"}'
    expected = '{\n    "x": "雪"\n}'
    size = len(expected.encode("utf-8"))
    assert format_json_record(source, max_bytes=size) == expected
    with pytest.raises(RowBlockTooLargeError):
        format_json_record(source, max_bytes=size - 1)


def test_deep_indentation_exceeds_budget_without_recursion() -> None:
    with pytest.raises(RowBlockTooLargeError):
        format_json_record("[" * 1000 + "0" + "]" * 1000, max_bytes=4096)


def test_nonfinite_json_rewrite_preserves_strings_and_number_spelling() -> None:
    record = r'{"text":"\"NaN\" and \\Infinity","exact":0.123456789012345678901,"value":-Infinity}'
    expected = r'{"text":"\"NaN\" and \\Infinity","exact":0.123456789012345678901,"value":"-Infinity"}'
    assert quote_nonfinite_json_tokens(record) == expected
