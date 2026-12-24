/** Row-count and cache-availability guards for multi-range grid clipboard copies. */

import _ from "lodash";

type SelectedRowRange = {
  startRow?: { rowIndex: number } | null;
  endRow?: { rowIndex: number } | null;
};

type CopyIssue = "too_many" | "unloaded" | null;

const MAX_COPY_ROWS = 50_000;

/** Sum inclusive row counts across `ranges`, ignoring entries missing `startRow` or `endRow`. */
function selectedRowCount(ranges: readonly SelectedRowRange[]): number {
  return _.sumBy(ranges, (range) => {
    if (!range.startRow || !range.endRow) return 0;
    return Math.abs(range.endRow.rowIndex - range.startRow.rowIndex) + 1;
  });
}

/**
 * Update the active copy warning after a range selection event.
 *
 * Returns `"too_many"` whenever `rowCount > MAX_COPY_ROWS`, clears `"too_many"`
 * once `rowCount` is within the limit (and clears any notice when `changed` is
 * true), and otherwise preserves `"unloaded"`.
 */
function noticeAfterRangeChange(current: CopyIssue, changed: boolean, rowCount: number): CopyIssue {
  if (rowCount > MAX_COPY_ROWS) return "too_many";
  if (changed || current === "too_many") return null;
  return current;
}

/**
 * Return `"too_many"` if `ranges` exceed `MAX_COPY_ROWS`, `"unloaded"` if any selected row fails `isLoaded`, or `null`.
 */
function copyIssue(ranges: readonly SelectedRowRange[], isLoaded: (rowIndex: number) => boolean): CopyIssue {
  if (selectedRowCount(ranges) > MAX_COPY_ROWS) return "too_many";
  for (const range of ranges) {
    if (!range.startRow || !range.endRow) continue;
    const start = Math.min(range.startRow.rowIndex, range.endRow.rowIndex);
    const end = Math.max(range.startRow.rowIndex, range.endRow.rowIndex);
    for (let rowIndex = start; rowIndex <= end; rowIndex += 1) {
      if (!isLoaded(rowIndex)) return "unloaded";
    }
  }
  return null;
}

export { MAX_COPY_ROWS, type SelectedRowRange, type CopyIssue, selectedRowCount, noticeAfterRangeChange, copyIssue };
