import type { JsonResultPage } from "./jsonResultApi";

export const JSON_PAGE_SIZE = 25;

export type JsonFeedRecord = {
  text: string;
  row: number;
  firstLine: number;
  lineCount: number;
};

export type JsonFeed = {
  records: JsonFeedRecord[];
  nextLine: number;
  endOfResult: boolean;
};

export const EMPTY_JSON_FEED: JsonFeed = { records: [], nextLine: 2, endOfResult: false };

/** Append one adjacent server page while retaining document line numbers. */
export function appendJsonPage(current: JsonFeed, page: JsonResultPage): JsonFeed {
  if (current.endOfResult || page.start_row !== current.records.length
    || (page.records.length === 0 && !page.end_of_result)) {
    throw new Error("The JSON rows changed while loading. Run the query again.");
  }
  let nextLine = current.nextLine;
  const records = page.records.map((text, index) => {
    const lineCount = text.split("\n").length;
    const record = { text, row: page.start_row + index + 1, firstLine: nextLine, lineCount };
    nextLine += lineCount;
    return record;
  });
  return {
    records: [...current.records, ...records],
    nextLine,
    endOfResult: page.end_of_result,
  };
}
