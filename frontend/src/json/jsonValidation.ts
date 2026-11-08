const INVALID_JSON_RECORD_MESSAGE = "This result contains values JSON cannot represent. Adjust the SQL query.";
const INVALID_JSON_PAGE_MESSAGE = "The server returned an invalid JSON page. Try again.";

/** Validate records without reserializing or rounding their displayed digits. */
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

export { INVALID_JSON_RECORD_MESSAGE, INVALID_JSON_PAGE_MESSAGE, validateJsonRecords };
