"""Slack Block Kit table preview formatter and display budgets.

`render_preview` formats query rows within `MAX_ROWS` (50), `MAX_COLUMNS` (10),
`MAX_CELL_CHARS` (120), `TABLE_CHAR_BUDGET` (19,000), and `SCHEMA_CHAR_BUDGET`
(2,800) so messages stay under Slack's Block Kit text and table limits.
"""

import math
from collections.abc import Sequence
from typing import Literal, TypedDict

from rowside.domain.file_info import FileInfo
from rowside.domain.query_result import MAX_SAFE_JSON_INTEGER, CellValue, QueryResult

MAX_ROWS = 50
MAX_COLUMNS = 10
MAX_CELL_CHARS = 120
TABLE_CHAR_BUDGET = 19_000  # Slack's documented hard limit is 20,000.
SCHEMA_CHAR_BUDGET = 2_800  # Section text has a separate 3,000-character limit.


class _TextCell(TypedDict):
    type: Literal["raw_text"]
    text: str


class _NumberCell(TypedDict):
    type: Literal["raw_number"]
    value: int | float
    text: str


type _PreviewCell = _TextCell | _NumberCell


def render_preview(
    file_info: FileInfo,
    query_result: QueryResult,
    selected_columns: Sequence[int] | None = None,
    *,
    title: str = "Parquet preview",
    description: str | None = None,
    row_label: str = "preview rows",
) -> dict[str, object]:
    """Build a Slack message with file information and a bounded result table.

    Retains row order while enforcing `MAX_ROWS`, `MAX_COLUMNS`,
    `MAX_CELL_CHARS`, `TABLE_CHAR_BUDGET`, and `SCHEMA_CHAR_BUDGET`. Neutralizes
    newlines, backticks, and `&`/`<`/`>` in filenames and schema entries,
    formats integers beyond `MAX_SAFE_JSON_INTEGER` and non-finite floats as
    `raw_text`, and replaces empty strings with a non-breaking space for Slack
    table cells. `title`, `description`, and `row_label` are interpolated as-is
    without escaping or clipping, so callers must pass trusted, bounded text.

    Args:
        file_info: Source-file information and full schema.
        query_result: Ordered output columns and rows to display.
        selected_columns: Indexes into the query output, in display order. The
            default selects up to ten leading columns.
        title: Heading used in the message and table caption.
        description: Optional summary text to display in place of file size and row count.
        row_label: Phrase describing the displayed rows in the scope and fallback text.

    Returns:
        Slack message payload with `text` fallback and Block Kit `blocks`.

    Raises:
        ValueError: If selected columns are duplicated, out of bounds, or over
            `MAX_COLUMNS`.
    """
    indices = (
        tuple(range(min(len(query_result.columns), MAX_COLUMNS)))
        if selected_columns is None
        else tuple(selected_columns)
    )
    if len(indices) > MAX_COLUMNS or len(set(indices)) != len(indices):
        raise ValueError("select at most ten distinct columns")
    if any(index < 0 or index >= len(query_result.columns) for index in indices):
        raise ValueError("selected column index is outside the query result")

    table_rows = _table_rows(query_result, indices)

    shown_rows = max(0, len(table_rows) - 1)
    name = _escape(_clip(file_info.filename, MAX_CELL_CHARS))
    count = f"{file_info.row_count:,}" if file_info.row_count is not None else "unknown"
    row_summary = f"{count} rows in file" if file_info.row_count is not None else "row count unavailable"
    details = description if description is not None else f"{file_info.size_bytes:,} bytes · {row_summary}"
    summary = f"*{title}: {name}*\n{details}"
    scope = (
        f"Showing first {shown_rows} {row_label} and {len(indices)} selected columns. "
        "Sorting and filtering affect only these rows."
    )
    blocks: list[dict[str, object]] = [
        {"type": "section", "text": {"type": "mrkdwn", "text": summary}},
        {"type": "context", "elements": [{"type": "mrkdwn", "text": scope}]},
    ]
    if shown_rows:
        blocks.append(
            {
                "type": "data_table",
                "caption": f"{title}: {shown_rows} rows",
                "page_size": min(shown_rows, 10),
                "rows": table_rows,
            }
        )
    else:
        blocks.append({"type": "section", "text": {"type": "mrkdwn", "text": "No rows to show."}})
    blocks.append({"type": "section", "text": {"type": "mrkdwn", "text": _schema_text(file_info)}})
    notice = f" {description}" if description else ""
    return {
        "text": f"{title}: {name}; {shown_rows} {row_label}. {scope}{notice}",
        "blocks": blocks,
    }


def _table_rows(query_result: QueryResult, indices: tuple[int, ...]) -> list[list[_PreviewCell]]:
    """Build a bounded table from validated column indexes."""
    available_rows = query_result.rows[:MAX_ROWS]
    table_rows: list[list[_PreviewCell]] = []
    char_count = 0
    if indices and available_rows:
        header = [_cell(query_result.columns[index].name) for index in indices]
        table_rows.append(header)
        char_count = sum(len(cell["text"]) for cell in header)
        for row in available_rows:
            rendered = [_cell(row[index]) for index in indices]
            row_chars = sum(len(cell["text"]) for cell in rendered)
            if char_count + row_chars > TABLE_CHAR_BUDGET:
                break
            table_rows.append(rendered)
            char_count += row_chars
    return table_rows


def _clip(text: str, limit: int) -> str:
    return text if len(text) <= limit else text[: limit - 1] + "…"


def _escape(text: str) -> str:
    single_line = text.replace("\r", " ").replace("\n", " ").replace("`", "′")
    return single_line.replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;")


def _cell(value: CellValue) -> _PreviewCell:
    if value is None:
        return {"type": "raw_text", "text": "null"}
    if isinstance(value, bool):
        return {"type": "raw_text", "text": str(value).lower()}
    if isinstance(value, int):
        text = str(value)
        if abs(value) <= MAX_SAFE_JSON_INTEGER:
            return {"type": "raw_number", "value": value, "text": text}
        return {"type": "raw_text", "text": _clip(text, MAX_CELL_CHARS)}
    if isinstance(value, float):
        text = str(value)
        if math.isfinite(value):
            return {"type": "raw_number", "value": value, "text": text}
        return {"type": "raw_text", "text": text}
    # Slack requires nonempty cell text; a nonbreaking space displays as blank.
    return {"type": "raw_text", "text": _clip(value, MAX_CELL_CHARS) or "\u00a0"}


def _schema_text(file_info: FileInfo) -> str:
    lines = [f"*Schema ({len(file_info.columns)} columns)*"]
    used = len(lines[0])
    for index, column in enumerate(file_info.columns):
        name = _clip(_escape(column.name), MAX_CELL_CHARS)
        data_type = _clip(_escape(column.data_type), MAX_CELL_CHARS)
        line = f"• `{name}`: `{data_type}`"
        if used + len(line) + 1 > SCHEMA_CHAR_BUDGET:
            lines.append(f"… {len(file_info.columns) - index} more columns")
            break
        lines.append(line)
        used += len(line) + 1
    return "\n".join(lines)
