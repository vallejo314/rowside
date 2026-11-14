import type { ColumnState, GridApi, GridState } from "ag-grid-community";
import type { QueryRow, ResultSchema, ResultViewState } from "../api/types";
import type { ColumnLayout } from "../viewer/types";

/** Restore saved filters, sorts and column layout when a grid mounts. */
function createInitialGridState(grid: ResultViewState, layout: ColumnLayout[]): GridState {
  return {
    partialColumnState: true,
    filter: { filterModel: structuredClone(grid.filters) },
    sort: { sortModel: grid.sorts.map(({ column, direction }) => ({ colId: column, sort: direction })) },
    ...(layout.length
      ? {
          columnOrder: { orderedColIds: layout.map((column) => column.column) },
          columnSizing: {
            columnSizingModel: layout.map((column) => ({
              colId: column.column,
              width: column.width,
              ...(column.flex === null ? {} : { flex: column.flex }),
            })),
          },
          columnVisibility: {
            hiddenColIds: layout.filter((column) => column.hidden).map((column) => column.column),
          },
          columnPinning: {
            leftColIds: layout.filter((column) => column.pinned === "left").map((column) => column.column),
            rightColIds: layout.filter((column) => column.pinned === "right").map((column) => column.column),
          },
        }
      : {}),
  };
}

/** Read sort priority and copy the current filter model for saved view state. */
function readResultViewState(api: GridApi<QueryRow>, columns: ColumnState[] = api.getColumnState()): ResultViewState {
  return {
    sorts: columns
      .filter((column) => column.sort === "asc" || column.sort === "desc")
      .sort((a, b) => (a.sortIndex ?? 0) - (b.sortIndex ?? 0))
      .map((column) => ({ column: column.colId, direction: column.sort as "asc" | "desc" })),
    filters: structuredClone(api.getFilterModel()) as ResultViewState["filters"],
  };
}

/** Capture column settings with their source types for later reconciliation. */
function readColumnLayout(columns: ColumnState[], schema: ResultSchema): ColumnLayout[] {
  const types = new Map(schema.columns.map((column) => [column.name, column.data_type]));
  return columns.map((column) => ({
    column: column.colId,
    data_type: types.get(column.colId) ?? "",
    width: column.width ?? 120,
    flex: column.flex ?? null,
    hidden: column.hide ?? false,
    pinned: column.pinned === "right" ? "right" : column.pinned ? "left" : null,
  }));
}

export { createInitialGridState, readResultViewState, readColumnLayout };
