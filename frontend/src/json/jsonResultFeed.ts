import { type JsonResultPage } from "../api/contracts";

const JSON_PAGE_SIZE = 25;
const MAX_CACHED_JSON_PAGES = 8;
const JSON_ROWS_CHANGED_MESSAGE = "The JSON rows changed while loading. Run the query again.";

type JsonFeedRecord = {
  text: string;
  row: number;
  firstLine: number;
  lineCount: number;
};

type JsonFeed = {
  pages: ReadonlyMap<number, readonly JsonFeedRecord[]>;
  pageFirstLines: readonly number[];
  pageLineCounts: readonly (readonly number[])[];
  nextRow: number;
  nextLine: number;
  endOfResult: boolean;
};

const EMPTY_JSON_FEED: JsonFeed = {
  pages: new Map(),
  pageFirstLines: [],
  pageLineCounts: [],
  nextRow: 0,
  nextLine: 2,
  endOfResult: false,
};

/** Add the next server page and retain its line counts after its text is evicted. */
function appendJsonPage(current: JsonFeed, page: JsonResultPage): JsonFeed {
  if (
    current.endOfResult ||
    page.start_row !== current.nextRow ||
    page.start_row % JSON_PAGE_SIZE !== 0 ||
    page.records.length > JSON_PAGE_SIZE ||
    (current.nextRow > 0 && page.records.length === 0) ||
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
    pages: _cachePage(current.pages, page.start_row, records),
    pageFirstLines: [...current.pageFirstLines, current.nextLine],
    pageLineCounts: [...current.pageLineCounts, records.map(({ lineCount }) => lineCount)],
    nextRow: current.nextRow + records.length,
    nextLine,
    endOfResult: page.end_of_result,
  };
}

/** Restore an evicted page at its original row and physical line numbers. */
function restoreJsonPage(current: JsonFeed, page: JsonResultPage): JsonFeed {
  const pageIndex = page.start_row / JSON_PAGE_SIZE;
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

/** Choose a missing viewport page before fetching ahead at the result tail. */
function nextJsonPageStart(feed: JsonFeed, startIndex: number, endIndex: number, prefetchRows: number): number | null {
  if (feed.nextRow === 0) return feed.endOfResult ? null : 0;
  const firstRow = Math.max(0, Math.min(startIndex, feed.nextRow - 1) - prefetchRows);
  const lastRow = Math.min(feed.nextRow - 1, Math.max(endIndex, 0) + prefetchRows);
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

function jsonRecordAt(feed: JsonFeed, index: number): JsonFeedRecord | undefined {
  const pageStart = Math.floor(index / JSON_PAGE_SIZE) * JSON_PAGE_SIZE;
  return feed.pages.get(pageStart)?.[index - pageStart];
}

function jsonLineAt(feed: JsonFeed, index: number): number {
  const pageIndex = Math.floor(index / JSON_PAGE_SIZE);
  const lineCounts = feed.pageLineCounts[pageIndex];
  let line = feed.pageFirstLines[pageIndex];
  for (let offset = 0; offset < index % JSON_PAGE_SIZE; offset += 1) line += lineCounts[offset];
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
  appendJsonPage,
  restoreJsonPage,
  nextJsonPageStart,
  jsonRecordAt,
  jsonLineAt,
};
