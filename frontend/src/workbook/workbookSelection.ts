/**
 * Track workbook selection drafts and inspection validity. WorkbookPicker
 * owns preview navigation; useWorkbookPreview loads previews. The viewer owns
 * dataset publication.
 */
import type { CellRectangle, WorkbookInspection, WorkbookSelection, WorkbookSheet, WorkbookTable } from "./types";
import { parseRange, rangeAddress } from "./ranges";

const INITIAL_CUSTOM_RANGE = "A1:D20";

type WorkbookSelectionState = {
  sheet: WorkbookSheet | null;
  tableName: string;
  rangeText: string;
  hasHeaders: boolean;
  inspection: WorkbookInspection | null;
};

type WorkbookSelectionAction =
  | { type: "sheet"; sheet: WorkbookSheet | null }
  | { type: "table"; name: string }
  | { type: "range"; text: string }
  | { type: "rectangle"; rectangle: CellRectangle }
  | { type: "headers"; checked: boolean }
  | { type: "inspectionStarted" }
  | { type: "inspectionReceived"; selectionKey: string; result: WorkbookInspection };

type WorkbookSelectionResolution = {
  table: WorkbookTable | undefined;
  rectangle: CellRectangle | null;
  selection: WorkbookSelection | null;
  selectionKey: string;
};

/** Create an unselected draft before choosing the catalog's first visible worksheet. */
function createWorkbookSelectionState(): WorkbookSelectionState {
  return { sheet: null, tableName: "", rangeText: INITIAL_CUSTOM_RANGE, hasHeaders: true, inspection: null };
}

/**
 * Apply selection edits and accept inspection results for the current API selection.
 * Every selection edit clears inspection, even when it leaves the selection unchanged.
 * The caller returns the selectionKey captured when inspection started with the result.
 */
function workbookSelectionReducer(
  state: WorkbookSelectionState,
  action: WorkbookSelectionAction,
): WorkbookSelectionState {
  const next = { ...state, inspection: null };
  switch (action.type) {
    case "sheet": {
      const table = action.sheet?.tables[0];
      return {
        ...next,
        sheet: action.sheet,
        tableName: table?.name ?? "",
        rangeText: table ? rangeAddress(table.rectangle) : INITIAL_CUSTOM_RANGE,
      };
    }
    case "table": {
      const table = state.sheet?.tables.find((candidate) => candidate.name === action.name);
      return {
        ...next,
        tableName: table?.name ?? "",
        rangeText: table ? rangeAddress(table.rectangle) : state.rangeText,
      };
    }
    case "range":
      return { ...next, tableName: "", rangeText: action.text };
    case "rectangle":
      return { ...next, tableName: "", rangeText: rangeAddress(action.rectangle) };
    case "headers":
      return { ...next, hasHeaders: action.checked };
    case "inspectionStarted":
      return next;
    case "inspectionReceived":
      return action.selectionKey === resolveWorkbookSelection(state).selectionKey
        ? { ...state, inspection: action.result }
        : state;
  }
}

/**
 * Derive the selection rectangle, API selection, and inspection key. Invalid custom
 * ranges or missing worksheets produce a null selection. Native Tables send their
 * name with has_headers: true. The backend uses the Table's header and totals
 * metadata to interpret the selection.
 */
function resolveWorkbookSelection(state: WorkbookSelectionState): WorkbookSelectionResolution {
  const table = state.sheet?.tables.find((candidate) => candidate.name === state.tableName);
  const rectangle = table?.rectangle ?? parseRange(state.rangeText);
  let selection: WorkbookSelection | null = null;
  if (state.sheet) {
    if (table) {
      selection = { sheet_id: state.sheet.sheet_id, table_name: table.name, has_headers: true };
    } else if (rectangle) {
      selection = { sheet_id: state.sheet.sheet_id, rectangle, has_headers: state.hasHeaders };
    }
  }
  return { table, rectangle, selection, selectionKey: JSON.stringify(selection) };
}

export {
  createWorkbookSelectionState,
  workbookSelectionReducer,
  resolveWorkbookSelection,
  type WorkbookSelectionAction,
};
