import _ from "lodash";

export const MAX_COPY_ROWS = 50_000;

export type SelectedRowRange = {
  startRow?: { rowIndex: number } | null;
  endRow?: { rowIndex: number } | null;
};

export type CopyIssue = "too_many" | "unloaded" | null;

/** Count rows across selected ranges, including both ends of each range. */
export function selectedRowCount(ranges: readonly SelectedRowRange[]): number {
  return _.sumBy(ranges, (range) => {
    if (!range.startRow || !range.endRow) return 0;
    return Math.abs(range.endRow.rowIndex - range.startRow.rowIndex) + 1;
  });
}

/** Keep an unloaded-row warning until the user changes the selected range. */
export function noticeAfterRangeChange(current: CopyIssue, changed: boolean, rowCount: number): CopyIssue {
  if (rowCount > MAX_COPY_ROWS) return "too_many";
  if (changed || current === "too_many") return null;
  return current;
}

/** Enforce the row limit and reject ranges containing uncached rows. */
export function copyIssue(ranges: readonly SelectedRowRange[], isLoaded: (rowIndex: number) => boolean): CopyIssue {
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
