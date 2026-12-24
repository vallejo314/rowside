/**
 * Converters between AG Grid column/filter state and Rowside's `ResultViewState`
 * and `ColumnLayout` models.
 */

import type { ColumnState, GridApi, GridState } from "ag-grid-community";
import type { QueryRow, ResultSchema, ResultViewState } from "../api/types";
import type { ColumnLayout } from "../viewer/types";

/**
 * Build an AG Grid `initialState` object from saved sorts, filters, and column layout.
 *
 * Sets `partialColumnState: true`, clones `grid.filters` so AG Grid does not
 * mutate caller state, and omits column order/sizing/visibility/pinning blocks
 * when `layout` is empty.
 */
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

/** Read active sorts in `sortIndex` priority order alongside a cloned AG Grid filter model. */
function readResultViewState(api: GridApi<QueryRow>, columns: ColumnState[] = api.getColumnState()): ResultViewState {
  return {
    sorts: columns
      .filter((column) => column.sort === "asc" || column.sort === "desc")
      .sort((a, b) => (a.sortIndex ?? 0) - (b.sortIndex ?? 0))
      .map((column) => ({ column: column.colId, direction: column.sort as "asc" | "desc" })),
    filters: structuredClone(api.getFilterModel()) as ResultViewState["filters"],
  };
}

/**
 * Snapshot AG Grid `ColumnState` entries with their DuckDB `data_type` from `schema`.
 *
 * Defaults missing `width` to `120`, `flex` to `null`, `hide` to `false`, and
 * maps any truthy non-`"right"` `pinned` value to `"left"`.
 */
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
