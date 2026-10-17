import { describe, expect, it } from "vitest";
import { appendJsonPage, EMPTY_JSON_FEED } from "./jsonResultFeed";

describe("JSON result feed", () => {
  it("continues physical line numbers across server pages", () => {
    const first = appendJsonPage(EMPTY_JSON_FEED, {
      start_row: 0, records: ['{\n  "id": 1\n}', '{"id":2}'], end_of_result: false,
    });
    const last = appendJsonPage(first, {
      start_row: 2, records: ['{\n  "id": 3\n}'], end_of_result: true,
    });
    expect(last.records.map(({ row, firstLine }) => [row, firstLine])).toEqual([[1, 2], [2, 5], [3, 6]]);
    expect(last.nextLine).toBe(9);
    expect(last.endOfResult).toBe(true);
  });

  it("rejects missing pages instead of silently renumbering the result", () => {
    expect(() => appendJsonPage(EMPTY_JSON_FEED, {
      start_row: 25, records: ['{}'], end_of_result: false,
    })).toThrow("rows changed");
    expect(appendJsonPage(EMPTY_JSON_FEED, {
      start_row: 0, records: [], end_of_result: true,
    }).nextLine).toBe(2);
  });
});
