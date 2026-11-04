import { expect, it } from "vitest";
import type { WorkbookInspection } from "./contracts";
import { createWorkbookSelectionState, resolveWorkbookSelection, workbookSelectionReducer } from "./workbookSelection";

it("rejects inspection results for a previous header interpretation", () => {
  const sheet = { sheet_id: "orders", name: "Orders", hidden: false, tables: [] };
  let state = workbookSelectionReducer(createWorkbookSelectionState(), { type: "sheet", sheet });
  const original = resolveWorkbookSelection(state);
  state = workbookSelectionReducer(state, { type: "headers", checked: false });
  const result: WorkbookInspection = {
    sheet_name: sheet.name,
    rectangle: original.rectangle!,
    columns: [],
    row_count: 20,
    warnings: [],
  };
  state = workbookSelectionReducer(state, { type: "inspectionReceived", selectionKey: original.selectionKey, result });
  expect(state.inspection).toBeNull();
  const current = resolveWorkbookSelection(state);
  state = workbookSelectionReducer(state, { type: "inspectionReceived", selectionKey: current.selectionKey, result });
  expect(state.inspection).toBe(result);
  expect(current.selection).toEqual({ sheet_id: "orders", rectangle: original.rectangle, has_headers: false });
});

it("does not revive an inspection after editing back to the inspected range", () => {
  let state = workbookSelectionReducer(createWorkbookSelectionState(), {
    type: "sheet",
    sheet: { sheet_id: "orders", name: "Orders", hidden: false, tables: [] },
  });
  const { selectionKey, rectangle } = resolveWorkbookSelection(state);
  state = workbookSelectionReducer(state, {
    type: "inspectionReceived",
    selectionKey,
    result: { sheet_name: "Orders", rectangle: rectangle!, columns: [], row_count: 19, warnings: [] },
  });
  state = workbookSelectionReducer(state, { type: "range", text: "invalid" });
  expect(resolveWorkbookSelection(state).selection).toBeNull();
  state = workbookSelectionReducer(state, { type: "range", text: "A1:D20" });
  expect(resolveWorkbookSelection(state).selectionKey).toBe(selectionKey);
  expect(state.inspection).toBeNull();
});
