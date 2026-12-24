"""Token-preserving JSON formatter (`format_json_record`) and non-finite quoter (`quote_nonfinite_json_tokens`).

Indents DuckDB-emitted JSON strings without parsing numbers into Python floats
so high-precision decimals and 64-bit integers keep their exact SQL text.
"""

import re

from rowside.domain.query_errors import RowBlockTooLargeError

_TOKENS = re.compile(r'"(?:\\.|[^"\\])*"|[{}\[\],:]|[^\s{}\[\],:]+')

_JSON_STRING_OR_NONFINITE = re.compile(
    r"""
    (?P<string> "(?:\\.|[^"\\])*" )
    |
    (?P<token> (?<=[\s:,\[]) -?(?:nan|inf(?:inity)?) (?=[\s,\]}]) )
    """,
    re.VERBOSE | re.IGNORECASE,
)
"""Match complete JSON strings or bare nonfinite values between JSON separators.

The string branch consumes escaped quotes and backslashes first, keeping token-like
text inside strings untouched.
"""


def quote_nonfinite_json_tokens(record: str) -> str:
    """Quote bare nonfinite values while leaving JSON strings and numbers intact."""
    return _JSON_STRING_OR_NONFINITE.sub(lambda match: match.group("string") or f'"{match.group("token")}"', record)


def format_json_record(record: str, *, max_bytes: int) -> str:
    """Format trusted JSON without parsing numbers or recursing through containers.

    Args:
        record: Valid JSON from DuckDB, with nonfinite values already quoted.
        max_bytes: Remaining UTF-8 content budget for this page.

    Raises:
        RowBlockTooLargeError: If the indented output exceeds the budget.
    """
    if len(record) > max_bytes:
        raise RowBlockTooLargeError("JSON page exceeds the response limit")
    parts: list[str] = []
    size = 0
    depth = 0
    previous = ""

    def _append(part: str) -> None:
        nonlocal size
        size += len(part.encode("utf-8"))
        if size > max_bytes:
            raise RowBlockTooLargeError("JSON page exceeds the response limit")
        parts.append(part)

    for match in _TOKENS.finditer(record):
        token = match.group()
        if token in ("}", "]"):
            depth -= 1
            if previous not in ("{", "["):
                _append("\n" + "    " * depth)
        elif previous in ("{", "["):
            _append("\n" + "    " * depth)
        if token == ",":
            _append(",\n" + "    " * depth)
        elif token == ":":
            _append(": ")
        else:
            _append(token)
        if token in ("{", "["):
            depth += 1
        previous = token
    return "".join(parts)
