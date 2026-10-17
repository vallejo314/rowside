import { describe, expect, it } from "vitest";
import { EMPTY_JSON_WINDOW, jsonRowOffset, mergeJsonPage } from "./jsonResultWindow";
import { formatJsonPage } from "./jsonResultApi";

describe("scrolling JSON result window", () => {
  it("loads adjacent pages and keeps the last hundred rows", () => {
    let current = EMPTY_JSON_WINDOW;
    for (let start = 0; start < 125; start += 25) {
      const page = { start_row: start, records: Array.from({ length: 25 }, (_, i) => `{"id":${start + i}}`), end_of_result: false };
      const merged = mergeJsonPage(current, page, "next");
      current = merged.window;
      if (start === 100) expect(merged.anchor).toEqual({ oldIndex: 25, newIndex: 0 });
    }
    expect(current.startRow).toBe(25);
    expect(current.records).toHaveLength(100);

    const previous = mergeJsonPage(current, {
      start_row: 0, records: Array.from({ length: 25 }, (_, i) => `{"id":${i}}`), end_of_result: false,
    }, "previous");
    expect(previous.window.startRow).toBe(0);
    expect(previous.window.records).toHaveLength(100);
    expect(previous.anchor).toEqual({ oldIndex: 0, newIndex: 25 });
  });

  it("knows the end of the result even after earlier rows are loaded", () => {
    const first = mergeJsonPage(EMPTY_JSON_WINDOW, {
      start_row: 0, records: ['{"id":1}'], end_of_result: false,
    }, "next").window;
    const last = mergeJsonPage(first, {
      start_row: 1, records: ['{"id":2}'], end_of_result: true,
    }, "next").window;
    expect(last.endRow).toBe(2);
    expect(() => mergeJsonPage(last, { start_row: 3, records: [], end_of_result: true }, "next"))
      .toThrow("rows changed");
  });

  it("locates a row in the formatted document without parsing large integers", () => {
    const records = ['{\n  "id": 9007199254740993\n}', '{"id":2}'];
    const formatted = formatJsonPage(records);
    expect(formatted.slice(jsonRowOffset(records, 1))).toMatch(/^  \{"id":2\}/);
  });
});
