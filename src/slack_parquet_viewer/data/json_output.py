"""Indent database-generated JSON while retaining exact scalar tokens."""

import re

from slack_parquet_viewer.domain.query_errors import RowBlockTooLargeError

_TOKENS = re.compile(r'"(?:\\.|[^"\\])*"|[{}\[\],:]|[^\s{}\[\],:]+')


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
