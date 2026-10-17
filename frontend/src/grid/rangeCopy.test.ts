import { describe, expect, it } from "vitest";
import { copyIssue, MAX_COPY_ROWS, noticeAfterRangeChange, selectedRowCount } from "./rangeCopy";

describe("range copying", () => {
  it("allows 50,000 loaded rows even when the range is not block-aligned", () => {
    const ranges = [{ startRow: { rowIndex: 1 }, endRow: { rowIndex: MAX_COPY_ROWS } }];
    expect(selectedRowCount(ranges)).toBe(MAX_COPY_ROWS);
    expect(copyIssue(ranges, () => true)).toBeNull();
  });

  it("rejects larger selections before checking cached rows", () => {
    const ranges = [{ startRow: { rowIndex: 0 }, endRow: { rowIndex: MAX_COPY_ROWS } }];
    expect(
      copyIssue(ranges, () => {
        throw new Error("Should not inspect the cache");
      }),
    ).toBe("too_many");
  });

  it("catches unloaded rows within the copy limit", () => {
    const ranges = [{ startRow: { rowIndex: 0 }, endRow: { rowIndex: 38 } }];
    expect(copyIssue(ranges, (index) => index < 20 || index >= 30)).toBe("unloaded");
  });

  it("counts separate ranges together", () => {
    const ranges = [
      { startRow: { rowIndex: 0 }, endRow: { rowIndex: 24_999 } },
      { startRow: { rowIndex: 50_000 }, endRow: { rowIndex: 75_000 } },
    ];
    expect(selectedRowCount(ranges)).toBe(MAX_COPY_ROWS + 1);
    expect(copyIssue(ranges, () => true)).toBe("too_many");
  });

  it("keeps an unloaded warning through a repeated event for the same selection", () => {
    expect(noticeAfterRangeChange("unloaded", false, 26)).toBe("unloaded");
    expect(noticeAfterRangeChange("unloaded", true, 26)).toBeNull();
    expect(noticeAfterRangeChange("too_many", false, 26)).toBeNull();
    expect(noticeAfterRangeChange(null, true, MAX_COPY_ROWS + 1)).toBe("too_many");
  });
});
