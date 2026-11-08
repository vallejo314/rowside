import { describe, expect, it } from "vitest";
import {
  appendJsonPage,
  EMPTY_JSON_FEED,
  JSON_PAGE_SIZE,
  jsonLineAt,
  jsonRecordAt,
  MAX_CACHED_JSON_PAGES,
  nextJsonPageStart,
  restoreJsonPage,
} from "./jsonResultFeed";

function page(startRow: number, endOfResult: boolean) {
  return {
    start_row: startRow,
    records: Array.from({ length: JSON_PAGE_SIZE }, (_, index) =>
      index % 5 === 0 ? `{\n  "id": ${startRow + index + 1}\n}` : `{"id":${startRow + index + 1}}`,
    ),
    end_of_result: endOfResult,
  };
}

describe("JSON result feed", () => {
  it("rejects an empty tail after a page already promised more rows", () => {
    const first = appendJsonPage(EMPTY_JSON_FEED, page(0, false));
    expect(() => appendJsonPage(first, { start_row: 25, records: [], end_of_result: true })).toThrow("rows changed");
    expect(first.nextRow).toBe(25);
    expect(first.endOfResult).toBe(false);
  });

  it("continues physical line numbers across server pages", () => {
    const first = appendJsonPage(EMPTY_JSON_FEED, page(0, false));
    expect(nextJsonPageStart(first, 10, 20, 10)).toBe(JSON_PAGE_SIZE);
    const last = appendJsonPage(first, {
      start_row: JSON_PAGE_SIZE,
      records: ['{\n  "id": 26\n}'],
      end_of_result: true,
    });
    expect(
      [jsonRecordAt(last, 0), jsonRecordAt(last, 1), jsonRecordAt(last, 25)].map((record) => [
        record?.row,
        record?.firstLine,
      ]),
    ).toEqual([
      [1, 2],
      [2, 5],
      [26, 37],
    ]);
    expect(last.nextLine).toBe(40);
    expect(last.endOfResult).toBe(true);
    expect(nextJsonPageStart(last, 25, 25, 10)).toBeNull();
  });

  it("rejects missing pages instead of silently renumbering the result", () => {
    expect(() =>
      appendJsonPage(EMPTY_JSON_FEED, {
        start_row: 25,
        records: ["{}"],
        end_of_result: false,
      }),
    ).toThrow("rows changed");
    expect(
      appendJsonPage(EMPTY_JSON_FEED, {
        start_row: 0,
        records: [],
        end_of_result: true,
      }).nextLine,
    ).toBe(2);
  });

  it("refetches evicted pages during repeated forward and backward scrolling", () => {
    let feed = EMPTY_JSON_FEED;
    for (let pageIndex = 0; pageIndex < 12; pageIndex += 1) {
      feed = appendJsonPage(feed, page(pageIndex * JSON_PAGE_SIZE, pageIndex === 11));
      expect(feed.pages.size).toBeLessThanOrEqual(MAX_CACHED_JSON_PAGES);
    }
    expect(feed.nextRow).toBe(300);
    expect(feed.nextLine).toBe(422);
    expect(feed.pages.has(0)).toBe(false);

    for (const pageIndex of [0, 1, 2, 3, 4, 5, 6, 7, 8, 0, 11]) {
      const startRow = pageIndex * JSON_PAGE_SIZE;
      const missing = !feed.pages.has(startRow);
      expect(nextJsonPageStart(feed, startRow, startRow + 2, 0)).toBe(missing ? startRow : null);
      if (missing) feed = restoreJsonPage(feed, page(startRow, pageIndex === 11));
      expect(feed.pages.size).toBeLessThanOrEqual(MAX_CACHED_JSON_PAGES);
      expect(jsonRecordAt(feed, startRow)?.firstLine).toBe(2 + 35 * pageIndex);
      expect(jsonLineAt(feed, startRow + 11)).toBe(2 + 35 * pageIndex + 17);
    }
    expect(feed.nextRow).toBe(300);
    expect(feed.nextLine).toBe(422);
  });

  it("rejects a refetched page whose line layout changed", () => {
    let feed = EMPTY_JSON_FEED;
    for (let pageIndex = 0; pageIndex < 9; pageIndex += 1) {
      feed = appendJsonPage(feed, page(pageIndex * JSON_PAGE_SIZE, pageIndex === 8));
    }
    expect(() =>
      restoreJsonPage(feed, {
        ...page(0, false),
        records: Array(JSON_PAGE_SIZE).fill("{}"),
      }),
    ).toThrow("rows changed");
  });
});
