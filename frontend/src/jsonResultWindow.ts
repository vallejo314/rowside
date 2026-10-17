import type { JsonResultPage } from "./jsonResultApi";

export const JSON_PAGE_SIZE = 25;
const MAX_WINDOW_ROWS = 100;
// About 8 million UTF-16 code units across loaded pages; a single page may be larger.
const MAX_WINDOW_CHARACTERS = 8 * 1024 * 1024;

export type JsonWindow = {
  startRow: number;
  records: string[];
  endRow: number | null;
};

export type JsonDirection = "next" | "previous";

export type WindowMerge = {
  window: JsonWindow;
  anchor: { oldIndex: number; newIndex: number } | null;
};

export const EMPTY_JSON_WINDOW: JsonWindow = { startRow: 0, records: [], endRow: null };

/** Keep adjacent JSON pages in a bounded window for continuous scrolling. */
export function mergeJsonPage(current: JsonWindow, page: JsonResultPage, direction: JsonDirection): WindowMerge {
  if (page.records.length === 0 && !page.end_of_result) {
    throw new Error("The JSON rows changed while loading. Run the query again.");
  }
  if (direction === "next" && page.start_row !== current.startRow + current.records.length) {
    throw new Error("The JSON rows changed while loading. Run the query again.");
  }
  if (direction === "previous" && page.start_row + page.records.length !== current.startRow) {
    throw new Error("The JSON rows changed while loading. Run the query again.");
  }

  const records = direction === "next"
    ? [...current.records, ...page.records]
    : [...page.records, ...current.records];
  let startRow = direction === "next" ? current.startRow : page.start_row;
  const keepAtLeast = page.records.length;
  let removed = 0;
  while (records.length > keepAtLeast && (records.length > MAX_WINDOW_ROWS || characterCount(records) > MAX_WINDOW_CHARACTERS)) {
    const count = Math.min(JSON_PAGE_SIZE, records.length - keepAtLeast);
    if (direction === "next") {
      records.splice(0, count);
      startRow += count;
    } else {
      records.splice(-count, count);
    }
    removed += count;
  }

  const endRow = page.end_of_result
    ? page.start_row + page.records.length
    : current.endRow;
  const oldIndex = direction === "next" ? removed : 0;
  const newIndex = direction === "next" ? 0 : page.records.length;
  const anchor = current.records.length > 0 && oldIndex < current.records.length
    && newIndex < records.length ? { oldIndex, newIndex } : null;
  return { window: { startRow, records, endRow }, anchor };
}

/** Find a row's character offset in the displayed JSON array. */
export function jsonRowOffset(records: string[], index: number): number {
  let offset = 2; // Opening bracket and newline.
  for (let row = 0; row < index; row += 1) {
    offset += records[row].length + records[row].split("\n").length * 2 + 2;
  }
  return offset;
}

function characterCount(records: string[]): number {
  return records.reduce((count, record) => count + record.length, 0);
}
