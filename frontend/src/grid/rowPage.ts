/**
 * Row-block schema validation and positional key mapping for AG Grid infinite pages.
 */

import type { QueryRow, QueryRowBlock, ResultSchema } from "../api/types";

type RowPageExpectation = ResultSchema & { startRow: number; endRow: number };
type GridRowPage = { rows: QueryRow[]; lastRow: number | undefined };

const GRID_RESULT_CHANGED_MESSAGE = "The SQL result changed while loading rows. Run the query again.";
const INVALID_ROW_PAGE_MESSAGE = "The server returned an invalid row page. Try again.";

/** Thrown when a paged block's offset or column schema no longer matches the mounted result. */
class ResultChangedError extends Error {
  constructor() {
    super(GRID_RESULT_CHANGED_MESSAGE);
  }
}

/**
 * Validate `block` against `{ columns, startRow, endRow }` and map each row to `c0`, `c1`, ... keys.
 *
 * Throws `Error(INVALID_ROW_PAGE_MESSAGE)` for malformed structure, row width
 * mismatches, non-finite numbers, or partial non-final pages; throws
 * `ResultChangedError` if `start_row` or column names/types differ from the
 * expected schema. Returns `lastRow` only when `block.end_of_result` is true.
 */
function readRowPage(block: QueryRowBlock | undefined, { columns, startRow, endRow }: RowPageExpectation): GridRowPage {
  if (
    !block ||
    !Array.isArray(block.columns) ||
    !Array.isArray(block.rows) ||
    typeof block.end_of_result !== "boolean" ||
    !Number.isSafeInteger(block.start_row) ||
    block.start_row < 0 ||
    block.columns.some(
      (column) => !column || typeof column.name !== "string" || typeof column.data_type !== "string",
    ) ||
    block.rows.length > endRow - startRow ||
    (!block.end_of_result && block.rows.length !== endRow - startRow)
  )
    throw new Error(INVALID_ROW_PAGE_MESSAGE);
  if (
    block.start_row !== startRow ||
    block.columns.length !== columns.length ||
    block.columns.some(
      (column, index) => column.name !== columns[index].name || column.data_type !== columns[index].data_type,
    )
  )
    throw new ResultChangedError();
  const rows = block.rows.map((cells) => {
    if (
      !Array.isArray(cells) ||
      cells.length !== columns.length ||
      cells.some(
        (cell) =>
          cell !== null &&
          typeof cell !== "string" &&
          typeof cell !== "boolean" &&
          !(typeof cell === "number" && Number.isFinite(cell)),
      )
    )
      throw new Error(INVALID_ROW_PAGE_MESSAGE);
    return Object.fromEntries(cells.map((cell, index) => [`c${index}`, cell]));
  });
  return { rows, lastRow: block.end_of_result ? startRow + rows.length : undefined };
}

export { type GridRowPage, readRowPage, ResultChangedError, GRID_RESULT_CHANGED_MESSAGE, INVALID_ROW_PAGE_MESSAGE };
