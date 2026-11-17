import type { JsonResultPage, QueryRowBlock, ResultSchema } from "../../src/api/types";

const TABLE_RESULT_ID = "touch-table-result";
const JSON_RESULT_ID = "touch-json-result";
const FIRST_ID = 9007199254740993n;
const LONG_VALUE = "Complete delivery instructions for touch reading. ".repeat(40) + "END_OF_COMPLETE_VALUE";
const TABLE_COLUMNS: ResultSchema["columns"] = [
  { name: "id", data_type: "BIGINT" },
  { name: "status", data_type: "VARCHAR" },
  ...Array.from({ length: 9 }, (_, index) => ({ name: `column_${index + 3}`, data_type: "INTEGER" })),
  { name: "column_12", data_type: "VARCHAR" },
];
const TABLE_ROWS = Array.from({ length: 300 }, (_, index) => [
  (FIRST_ID + BigInt(index)).toString(),
  index < 200 ? "Ready" : "Review",
  ...Array.from({ length: 9 }, (_, column) => index * 100 + column),
  index === 0 ? LONG_VALUE.slice(0, 1024) + "…" : `Delivery instructions for row ${index + 1}`,
]);
const REVIEW_ROWS = TABLE_ROWS.slice(200);
const JSON_RECORDS = Array.from(
  { length: 60 },
  (_, index) =>
    `{\n  "id": ${FIRST_ID + BigInt(index)},\n  "status": "Ready",\n  "customer_delivery_instructions": ${JSON.stringify(index === 0 ? LONG_VALUE : `Delivery instructions for row ${index + 1}`)},\n  "tail": "End of row ${index + 1}"\n}`,
);

/** Slice one of two predefined result sets; these fixtures do not evaluate SQL. */
function readingRows(start: number, end: number, reviewOnly = false): QueryRowBlock {
  const rows = reviewOnly ? REVIEW_ROWS : TABLE_ROWS;
  return { columns: TABLE_COLUMNS, rows: rows.slice(start, end), start_row: start, end_of_result: end >= rows.length };
}

/** Return formatted JSON records without parsing their large numeric tokens. */
function readingJsonPage(start: number, end: number): JsonResultPage {
  return { records: JSON_RECORDS.slice(start, end), start_row: start, end_of_result: end >= JSON_RECORDS.length };
}

export { TABLE_RESULT_ID, JSON_RESULT_ID, FIRST_ID, LONG_VALUE, TABLE_COLUMNS, readingRows, readingJsonPage };
