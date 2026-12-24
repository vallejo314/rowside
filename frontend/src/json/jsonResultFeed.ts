/**
 * Windowed JSON page feed with a bounded 8-page FIFO cache.
 *
 * Keeps up to `MAX_CACHED_JSON_PAGES` (8) decoded pages while retaining line
 * counts for evicted pages so window-local physical line numbers stay stable
 * across scrolling and refetches.
 */

import { type JsonResultPage } from "../api/types";

type JsonFeedRecord = {
  text: string;
  row: number;
  firstLine: number;
  lineCount: number;
};

type JsonFeed = {
  startRow: number;
  pages: ReadonlyMap<number, readonly JsonFeedRecord[]>;
  pageFirstLines: readonly number[];
  pageLineCounts: readonly (readonly number[])[];
  nextRow: number;
  nextLine: number;
  endOfResult: boolean;
};

const JSON_PAGE_SIZE = 25;
const MAX_CACHED_JSON_PAGES = 8;
const JSON_ROWS_CHANGED_MESSAGE = "The JSON rows changed while loading. Run the query again.";

const EMPTY_JSON_FEED: JsonFeed = {
  startRow: 0,
  pages: new Map(),
  pageFirstLines: [],
  pageLineCounts: [],
  nextRow: 0,
  nextLine: 2,
  endOfResult: false,
};

/**
 * Create an empty `JsonFeed` window starting at `startRow` (default `0`), with lines numbered from `2`.
 *
 * Throws `RangeError` unless `startRow` is a non-negative integer multiple of `JSON_PAGE_SIZE`.
 */
function createJsonFeed(startRow = 0): JsonFeed {
  if (!Number.isSafeInteger(startRow) || startRow < 0 || startRow % JSON_PAGE_SIZE !== 0)
    throw new RangeError("A JSON window must start at a nonnegative page boundary.");
  return { ...EMPTY_JSON_FEED, startRow, nextRow: startRow };
}

/**
 * Append the next sequential `page` to `current`, evicting the oldest cached page past `MAX_CACHED_JSON_PAGES`.
 *
 * Retains per-record line counts in `pageLineCounts` even after text is evicted.
 * Throws `Error(JSON_ROWS_CHANGED_MESSAGE)` if `current` already ended or
 * `page` violates expected offset or page-size invariants.
 */
function appendJsonPage(current: JsonFeed, page: JsonResultPage): JsonFeed {
  if (
    current.endOfResult ||
    page.start_row !== current.nextRow ||
    page.start_row % JSON_PAGE_SIZE !== 0 ||
    page.records.length > JSON_PAGE_SIZE ||
    (current.nextRow > current.startRow && page.records.length === 0) ||
    (!page.end_of_result && page.records.length !== JSON_PAGE_SIZE)
  ) {
    throw new Error(JSON_ROWS_CHANGED_MESSAGE);
  }
  let nextLine = current.nextLine;
  const records = page.records.map((text, index) => {
    const lineCount = text.split("\n").length;
    const record = { text, row: page.start_row + index + 1, firstLine: nextLine, lineCount };
    nextLine += lineCount;
    return record;
  });
  return {
    startRow: current.startRow,
    pages: _cachePage(current.pages, page.start_row, records),
    pageFirstLines: [...current.pageFirstLines, current.nextLine],
    pageLineCounts: [...current.pageLineCounts, records.map(({ lineCount }) => lineCount)],
    nextRow: current.nextRow + records.length,
    nextLine,
    endOfResult: page.end_of_result,
  };
}

/**
 * Refill a previously loaded page in `current`, verifying row count, line counts, and `end_of_result` still match.
 *
 * Throws `Error(JSON_ROWS_CHANGED_MESSAGE)` if the refetched page differs from
 * the recorded window geometry.
 */
function restoreJsonPage(current: JsonFeed, page: JsonResultPage): JsonFeed {
  const pageIndex = (page.start_row - current.startRow) / JSON_PAGE_SIZE;
  const lineCounts = current.pageLineCounts[pageIndex];
  const expectedEnd = current.endOfResult && page.start_row + page.records.length === current.nextRow;
  if (
    !Number.isInteger(pageIndex) ||
    !lineCounts ||
    page.end_of_result !== expectedEnd ||
    lineCounts.length !== page.records.length ||
    page.records.some((text, index) => text.split("\n").length !== lineCounts[index])
  ) {
    throw new Error(JSON_ROWS_CHANGED_MESSAGE);
  }
  let firstLine = current.pageFirstLines[pageIndex];
  const records = page.records.map((text, index) => {
    const lineCount = lineCounts[index];
    const record = { text, row: page.start_row + index + 1, firstLine, lineCount };
    firstLine += lineCount;
    return record;
  });
  return { ...current, pages: _cachePage(current.pages, page.start_row, records) };
}

/**
 * Choose the next page start offset to fetch, or `null` if the viewport and prefetch buffer are satisfied.
 *
 * Refills missing evicted pages within `[startIndex - prefetchRows, endIndex + prefetchRows]`
 * before advancing past `feed.nextRow`.
 */
function nextJsonPageStart(feed: JsonFeed, startIndex: number, endIndex: number, prefetchRows: number): number | null {
  if (feed.nextRow === feed.startRow) return feed.endOfResult ? null : feed.startRow;
  const firstRow = Math.max(feed.startRow, Math.min(startIndex, feed.nextRow - 1) - prefetchRows);
  const lastRow = Math.min(feed.nextRow - 1, Math.max(endIndex, feed.startRow) + prefetchRows);
  for (
    let pageStart = Math.floor(firstRow / JSON_PAGE_SIZE) * JSON_PAGE_SIZE;
    pageStart <= lastRow;
    pageStart += JSON_PAGE_SIZE
  ) {
    if (!feed.pages.has(pageStart)) return pageStart;
  }
  if (!feed.endOfResult && endIndex >= feed.nextRow - prefetchRows) return feed.nextRow;
  return null;
}

/** Read a record by its zero-based row index in the query result. */
function jsonRecordAt(feed: JsonFeed, index: number): JsonFeedRecord | undefined {
  const pageStart = Math.floor(index / JSON_PAGE_SIZE) * JSON_PAGE_SIZE;
  return feed.pages.get(pageStart)?.[index - pageStart];
}

/** Convert an absolute row index to the object's first line within this window. */
function jsonLineAt(feed: JsonFeed, index: number): number {
  const pageIndex = Math.floor((index - feed.startRow) / JSON_PAGE_SIZE);
  const lineCounts = feed.pageLineCounts[pageIndex];
  let line = feed.pageFirstLines[pageIndex];
  for (let offset = 0; offset < (index - feed.startRow) % JSON_PAGE_SIZE; offset += 1) line += lineCounts[offset];
  return line;
}

function _cachePage(
  current: ReadonlyMap<number, readonly JsonFeedRecord[]>,
  startRow: number,
  records: readonly JsonFeedRecord[],
): ReadonlyMap<number, readonly JsonFeedRecord[]> {
  const pages = new Map(current);
  pages.delete(startRow);
  pages.set(startRow, records);
  if (pages.size > MAX_CACHED_JSON_PAGES) pages.delete(pages.keys().next().value!);
  return pages;
}

export {
  JSON_PAGE_SIZE,
  MAX_CACHED_JSON_PAGES,
  JSON_ROWS_CHANGED_MESSAGE,
  type JsonFeedRecord,
  type JsonFeed,
  EMPTY_JSON_FEED,
  createJsonFeed,
  appendJsonPage,
  restoreJsonPage,
  nextJsonPageStart,
  jsonRecordAt,
  jsonLineAt,
};
