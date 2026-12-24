/** A1-notation range parsing, formatting, and 1-based Excel column-letter helpers. */

import type { CellRectangle } from "./types";

const MAX_SHEET_ROWS = 1_048_576;
const MAX_SHEET_COLUMNS = 16_384;

/**
 * Parse one A1 cell or range address (`A1`, `$B$2:$D$10`) into an inclusive `CellRectangle`, or `null` if invalid.
 *
 * Rejects sheet prefixes, reversed endpoints, and coordinates beyond
 * `MAX_SHEET_ROWS` (1,048,576) or `MAX_SHEET_COLUMNS` (16,384).
 */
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

/** Format an inclusive `CellRectangle` in A1 notation (collapsing single cells to e.g. `"B2"`). */
function rangeAddress(rectangle: CellRectangle): string {
  const first = `${columnLetters(rectangle.left)}${rectangle.top}`;
  const last = `${columnLetters(rectangle.right)}${rectangle.bottom}`;
  return first === last ? first : `${first}:${last}`;
}

/** Convert a 1-based Excel column index (`1` -> `"A"`, `27` -> `"AA"`) into column letters. */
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
