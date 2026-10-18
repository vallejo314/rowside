import { describe, expect, it } from "vitest";
import { columnLetters, parseRange, rangeAddress } from "./ranges";

describe("worksheet range coordinates", () => {
  it("preserves absolute coordinates and accepts Excel's final cell", () => {
    expect(parseRange(" $b$14:$d$17 ")).toEqual({ top: 14, left: 2, bottom: 17, right: 4 });
    expect(rangeAddress(parseRange("XFD1048576")!)).toBe("XFD1048576");
    expect(columnLetters(27)).toBe("AA");
  });
  it.each(["A0", "XFE1", "A1048577", "B4:A1", "Sheet1!A1:B2", "A1,B2", "A1:B", "A1:Z99999999"])(
    "rejects invalid or nonrectangular selection %s",
    (value) => {
      expect(parseRange(value)).toBeNull();
    },
  );
});
