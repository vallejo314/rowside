import type { CellRectangle } from "./contracts";

const MAX_SHEET_ROWS = 1_048_576;
const MAX_SHEET_COLUMNS = 16_384;

/** Parse one rectangle and reject sheet references, reversed endpoints, and out-of-bounds cells. */
function parseRange(value: string): CellRectangle | null {
  const match = /^\$?([a-z]{1,3})\$?([1-9]\d{0,6})(?::\$?([a-z]{1,3})\$?([1-9]\d{0,6}))?$/i.exec(value.trim());
  if (!match) return null;
  const left = columnNumber(match[1]);
  const top = Number(match[2]);
  const right = columnNumber(match[3] ?? match[1]);
  const bottom = Number(match[4] ?? match[2]);
  if (top > bottom || left > right || bottom > MAX_SHEET_ROWS || right > MAX_SHEET_COLUMNS) return null;
  return { top, left, bottom, right };
}

/** Format a rectangle for the range field and dataset summary. */
function rangeAddress(rectangle: CellRectangle): string {
  const first = `${columnLetters(rectangle.left)}${rectangle.top}`;
  const last = `${columnLetters(rectangle.right)}${rectangle.bottom}`;
  return first === last ? first : `${first}:${last}`;
}

/** Convert a one-based column to its worksheet label. */
function columnLetters(column: number): string {
  let result = "";
  while (column > 0) {
    result = String.fromCharCode(65 + ((column - 1) % 26)) + result;
    column = Math.floor((column - 1) / 26);
  }
  return result;
}

function columnNumber(value: string): number {
  return [...value.toUpperCase()].reduce((result, letter) => result * 26 + letter.charCodeAt(0) - 64, 0);
}

export { MAX_SHEET_ROWS, MAX_SHEET_COLUMNS, parseRange, rangeAddress, columnLetters };
