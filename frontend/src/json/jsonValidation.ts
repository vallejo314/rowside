const INVALID_JSON_RECORD_MESSAGE = "This result contains values JSON cannot represent. Adjust the SQL query.";

/** Validate records without reserializing or rounding their displayed digits. */
function validateJsonRecords(records: string[]): void {
  for (const record of records) {
    try {
      JSON.parse(record);
    } catch {
      throw new Error(INVALID_JSON_RECORD_MESSAGE);
    }
  }
}

export { INVALID_JSON_RECORD_MESSAGE, validateJsonRecords };
