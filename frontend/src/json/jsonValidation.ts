/** Structural and JSON-parse validation for server JSON result pages. */

import type { JsonResultPage } from "../api/types";
import { JSON_PAGE_SIZE, JSON_ROWS_CHANGED_MESSAGE } from "./jsonResultFeed";

const INVALID_JSON_RECORD_MESSAGE = "This result contains values JSON cannot represent. Adjust the SQL query.";
const INVALID_JSON_PAGE_MESSAGE = "The server returned an invalid JSON page. Try again.";

/**
 * Assert that `page` is a valid `JsonResultPage` aligned with `startRow` and <= `JSON_PAGE_SIZE` records.
 *
 * Throws `Error` with `INVALID_JSON_PAGE_MESSAGE`, `JSON_ROWS_CHANGED_MESSAGE`,
 * or `INVALID_JSON_RECORD_MESSAGE` on structural, offset/size-limit, or parse failures.
 */
function validateJsonPage(page: JsonResultPage | undefined, startRow: number): asserts page is JsonResultPage {
  if (
    !page ||
    !Array.isArray(page.records) ||
    typeof page.end_of_result !== "boolean" ||
    !Number.isSafeInteger(page.start_row) ||
    page.start_row < 0
  )
    throw new Error(INVALID_JSON_PAGE_MESSAGE);
  if (page.start_row !== startRow || page.records.length > JSON_PAGE_SIZE) throw new Error(JSON_ROWS_CHANGED_MESSAGE);
  validateJsonRecords(page.records);
}

/**
 * Assert that `records` is an array of valid JSON strings without mutating or reserializing their text.
 *
 * Throws `Error` with `INVALID_JSON_PAGE_MESSAGE` for non-array/non-string
 * entries or `INVALID_JSON_RECORD_MESSAGE` when `JSON.parse` fails.
 */
function validateJsonRecords(records: unknown): asserts records is string[] {
  if (!Array.isArray(records)) throw new Error(INVALID_JSON_PAGE_MESSAGE);
  for (const record of records) {
    if (typeof record !== "string") throw new Error(INVALID_JSON_PAGE_MESSAGE);
    try {
      JSON.parse(record);
    } catch {
      throw new Error(INVALID_JSON_RECORD_MESSAGE);
    }
  }
}

export { INVALID_JSON_RECORD_MESSAGE, INVALID_JSON_PAGE_MESSAGE, validateJsonPage, validateJsonRecords };
