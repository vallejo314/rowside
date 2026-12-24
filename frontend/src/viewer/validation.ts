/**
 * Strict client-side validators for saved-view definitions, workbook selections,
 * grid filters/sorts, column layouts, and recovery positions.
 *
 * Every validator rejects unexpected object fields and throws `Error` with a
 * user-facing message before invalid data mutates local state or leaves the browser.
 */

import { MAX_DISTINCT_VALUES, MAX_QUERY_ROWS, type ResultSchema, type ResultViewState } from "../api/types";
import type { ColumnLayout, JsonPosition, ReaderPosition, ResultSettings, SavedViewDefinition } from "./types";
import type { WorkbookSelection } from "../workbook/types";
import { MAX_SHEET_COLUMNS, MAX_SHEET_ROWS } from "../workbook/ranges";

const MAX_SQL_CHARACTERS = 32_768;

/** Validate a version-1 file `SavedViewDefinition`, including SQL, grid, layout, and nullable workbook selection. */
function validateDefinition(value: SavedViewDefinition): void {
  _requireFields(value, ["version", "source", "sql", "grid", "columns", "result_view"]);
  _requireValue(value?.version === 1, "Unsupported saved view version.");
  _requireFields(value.source, ["kind", "file_id", "workbook"]);
  _requireValue(value.source.kind === undefined || value.source.kind === "file", "Invalid file source kind.");
  _requireText(value.source?.file_id, 256, "File ID");
  validateSql(value.sql);
  validateGridState(value.grid);
  validateColumnLayout(value.columns);
  _requireValue(["table", "json"].includes(value.result_view), "Invalid result view.");
  if (value.source.workbook !== null) validateWorkbookSelection(value.source.workbook);
}

/** Validate a `WorkbookSelection` (1-20 digit `sheet_id` string, boolean `has_headers`, and `table_name` or bounded `rectangle`). */
function validateWorkbookSelection(selection: WorkbookSelection): void {
  _requireFields(selection, ["sheet_id", "table_name", "rectangle", "has_headers"]);
  _requireValue(
    typeof selection.sheet_id === "string" && /^\d{1,20}$/.test(selection.sheet_id),
    "Invalid worksheet ID.",
  );
  _requireValue(typeof selection.has_headers === "boolean", "Invalid header setting.");
  _requireValue(Boolean(selection.table_name) !== Boolean(selection.rectangle), "Choose a Table or range.");
  if (selection.table_name != null) _requireText(selection.table_name, 255, "Table name");
  if (selection.rectangle) {
    _requireFields(selection.rectangle, ["top", "left", "bottom", "right"]);
    const { top, left, bottom, right } = selection.rectangle;
    _requireValue(
      [top, bottom].every((n) => Number.isInteger(n) && n >= 1 && n <= MAX_SHEET_ROWS) &&
        [left, right].every((n) => Number.isInteger(n) && n >= 1 && n <= MAX_SHEET_COLUMNS) &&
        top <= bottom &&
        left <= right,
      "Invalid worksheet range.",
    );
  }
}

/** Require non-blank SQL within `1..MAX_SQL_CHARACTERS`. */
function validateSql(sql: string): void {
  _requireText(sql, MAX_SQL_CHARACTERS, "SQL");
  _requireValue(Boolean(sql.trim()), "Enter SQL before running the query.");
}

/** Validate `{ grid, columns }` result settings against grid and column-layout rules. */
function validateResultSettings(settings: ResultSettings): void {
  _requireFields(settings, ["grid", "columns"]);
  validateGridState(settings.grid);
  validateColumnLayout(settings.columns);
}

/** Validate a Table `ReaderPosition` (`row` in `0..MAX_QUERY_ROWS - 1`, `page` in `[0, 1]`, nullable `column`). */
function validateReaderPosition(position: ReaderPosition): void {
  _requireFields(position, ["row", "column", "page"]);
  _requireValue(
    Number.isSafeInteger(position.row) && position.row >= 0 && position.row < MAX_QUERY_ROWS,
    "Invalid scroll row.",
  );
  _requireValue(Number.isFinite(position.page) && position.page >= 0 && position.page <= 1, "Invalid page position.");
  if (position.column !== null) _requireText(position.column, 1024, "Scroll column");
}

/** Validate a `JsonPosition` (`row` in `0..MAX_QUERY_ROWS - 1`, finite `offset` in `[0, 1)`). */
function validateJsonPosition(position: JsonPosition): void {
  _requireFields(position, ["row", "offset"]);
  _requireValue(
    Number.isSafeInteger(position.row) && position.row >= 0 && position.row < MAX_QUERY_ROWS,
    "Invalid JSON scroll row.",
  );
  _requireValue(
    Number.isFinite(position.offset) && position.offset >= 0 && position.offset < 1,
    "Invalid JSON object position.",
  );
}

/**
 * Validate `grid` sorts (up to 10 unique columns) and string filters (up to 200 columns).
 *
 * When `schema` is provided, also requires every sort column to exist and every
 * filtered column to have `VARCHAR` type.
 */
function validateGridState(grid: ResultViewState, schema?: ResultSchema): void {
  _requireFields(grid, ["sorts", "filters"]);
  _requireValue(Boolean(grid && Array.isArray(grid.sorts) && grid.sorts.length <= 10), "Use at most 10 sort columns.");
  const names = new Set<string>();
  const columns = schema && new Map(schema.columns.map((column) => [column.name, column.data_type]));
  for (const sort of grid.sorts) {
    _requireFields(sort, ["column", "direction"]);
    _requireText(sort?.column, 1024, "Sort column");
    _requireValue(!names.has(sort.column), "Each sort column may appear only once.");
    names.add(sort.column);
    _requireValue(sort.direction === "asc" || sort.direction === "desc", "Invalid sort direction.");
    _requireValue(!columns || columns.has(sort.column), `Saved sort column is unavailable: ${sort.column}`);
  }
  _requireValue(
    Boolean(grid.filters && typeof grid.filters === "object" && !Array.isArray(grid.filters)),
    "Invalid filters.",
  );
  _requireValue(Object.keys(grid.filters).length <= 200, "Use at most 200 filters.");
  for (const [name, filter] of Object.entries(grid.filters)) {
    _requireText(name, 1024, "Filter column");
    _requireValue(
      !columns || columns.get(name) === "VARCHAR",
      `Saved filter column is unavailable or no longer text: ${name}`,
    );
    _requireValue(Boolean(filter), "Invalid filter.");
    if (filter.kind === "text") {
      _requireFields(filter, ["kind", "operator", "value"]);
      _requireValue(filter.operator === "contains" || filter.operator === "equals", "Invalid text filter operator.");
      _requireValue(typeof filter.value === "string" && filter.value.length > 0, "Enter a text filter value.");
    } else {
      _requireFields(filter, ["kind", "values"]);
      _requireValue(
        filter.kind === "values" &&
          Array.isArray(filter.values) &&
          filter.values.length <= MAX_DISTINCT_VALUES &&
          filter.values.every((item) => item === null || typeof item === "string"),
        "Invalid value filter.",
      );
    }
  }
}

/** Validate up to 200 unique `ColumnLayout` entries (width `40..10000`, flex `0..100` or `null`, visibility, pinning). */
function validateColumnLayout(layout: ColumnLayout[]): void {
  _requireValue(Array.isArray(layout) && layout.length <= 200, "Use at most 200 layout columns.");
  const names = new Set<string>();
  for (const column of layout) {
    _requireFields(column, ["column", "data_type", "width", "flex", "hidden", "pinned"]);
    _requireText(column?.column, 1024, "Layout column");
    _requireText(column.data_type, 1024, "Column type");
    _requireValue(!names.has(column.column), "Each layout column may appear only once.");
    names.add(column.column);
    _requireValue(
      Number.isFinite(column.width) && column.width >= 40 && column.width <= 10_000,
      "Invalid column width.",
    );
    _requireValue(
      column.flex === null || (Number.isFinite(column.flex) && column.flex >= 0 && column.flex <= 100),
      "Invalid column flex.",
    );
    _requireValue(typeof column.hidden === "boolean", "Invalid column visibility.");
    _requireValue(
      column.pinned === null || column.pinned === "left" || column.pinned === "right",
      "Invalid column pinning.",
    );
  }
}

function _requireFields(value: object, allowed: string[]): void {
  _requireValue(Boolean(value && typeof value === "object" && !Array.isArray(value)), "Expected an object.");
  _requireValue(
    Object.keys(value).every((key) => allowed.includes(key)),
    "Unexpected view fields.",
  );
}

function _requireText(value: string, max: number, label: string): void {
  _requireValue(
    typeof value === "string" && value.length >= 1 && value.length <= max,
    `${label} must contain 1–${max} characters.`,
  );
}

function _requireValue(condition: boolean, message: string): asserts condition {
  if (!condition) throw new Error(message);
}

export {
  MAX_SQL_CHARACTERS,
  validateDefinition,
  validateWorkbookSelection,
  validateSql,
  validateResultSettings,
  validateReaderPosition,
  validateJsonPosition,
  validateGridState,
  validateColumnLayout,
};
