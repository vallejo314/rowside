/**
 * Coordinate-locked AG Grid cell preview for selecting worksheet rectangles in `WorkbookPicker`.
 */

import _ from "lodash";
import { useEffect, useMemo, useRef, useState } from "react";
import { AgGridReact } from "ag-grid-react";
import type { ColDef, GridApi, ICellRendererParams } from "ag-grid-community";
import { viewerTheme } from "../grid/gridSetup";
import { spreadsheetSafeClipboardValue } from "../grid/clipboard";
import type { CellRectangle, WorkbookPreview, WorkbookPreviewCell } from "./types";
import { columnLetters } from "./ranges";

type PreviewRow = { row: number; cells: WorkbookPreviewCell[] };
const DEFAULT_PREVIEW_COLUMN: ColDef<PreviewRow> = {
  sortable: false,
  filter: false,
  editable: false,
  resizable: true,
  suppressMovable: true,
};

/**
 * Render a bounded worksheet preview window and synchronize single-range cell selection.
 *
 * Clips `selectedRectangle` to `preview.rectangle` when highlighting in AG Grid
 * and suppresses feedback loops during programmatic sync. Renders formula,
 * error, and truncation indicators, disabling interaction via `inert` when
 * `disabled`.
 */
function WorkbookGrid({
  preview,
  selectedRectangle,
  onSelect,
  disabled = false,
}: {
  preview: WorkbookPreview;
  selectedRectangle: CellRectangle | null;
  onSelect: (range: CellRectangle) => void;
  disabled?: boolean;
}) {
  const [gridApi, setGridApi] = useState<GridApi<PreviewRow> | null>(null);
  const synchronizingSelection = useRef(false);
  const clippedSelection = useMemo(() => {
    const visible = selectedRectangle
      ? {
          top: Math.max(selectedRectangle.top, preview.rectangle.top),
          bottom: Math.min(selectedRectangle.bottom, preview.rectangle.bottom),
          left: Math.max(selectedRectangle.left, preview.rectangle.left),
          right: Math.min(selectedRectangle.right, preview.rectangle.right),
        }
      : null;
    return visible && visible.top <= visible.bottom && visible.left <= visible.right ? visible : null;
  }, [preview.rectangle, selectedRectangle]);
  useEffect(() => {
    if (!gridApi) return;
    if (_.isEqual(_selectedRectangle(gridApi, preview.rectangle), clippedSelection)) return;
    synchronizingSelection.current = true;
    try {
      gridApi.clearCellSelection();
      if (clippedSelection)
        gridApi.addCellRange({
          rowStartIndex: clippedSelection.top - preview.rectangle.top,
          rowEndIndex: clippedSelection.bottom - preview.rectangle.top,
          columns: _.range(clippedSelection.left, clippedSelection.right + 1).map(String),
        });
    } finally {
      synchronizingSelection.current = false;
    }
  }, [clippedSelection, gridApi, preview.rectangle]);
  const rows = useMemo(
    () => preview.rows.map((cells, index) => ({ row: preview.rectangle.top + index, cells })),
    [preview],
  );
  const columns = useMemo<ColDef<PreviewRow>[]>(
    () => [
      {
        colId: "row",
        headerName: "",
        field: "row",
        pinned: "left",
        width: 65,
        resizable: false,
        suppressNavigable: true,
        lockPosition: true,
      },
      ...Array.from(
        { length: preview.rectangle.right - preview.rectangle.left + 1 },
        (_, index): ColDef<PreviewRow> => ({
          colId: String(preview.rectangle.left + index),
          headerName: columnLetters(preview.rectangle.left + index),
          width: 125,
          valueGetter: ({ data }) => data?.cells[index]?.value ?? null,
          cellRenderer: ({ data }: ICellRendererParams<PreviewRow>) => {
            const cell = data?.cells[index];
            const description = cell?.missing_cache
              ? "Formula has no saved result"
              : cell?.error
                ? "Excel error"
                : cell?.formula
                  ? "Saved formula result"
                  : "";
            return (
              <span
                className={cell?.error || cell?.missing_cache ? "workbook-grid__error" : undefined}
                title={`${description}${cell?.truncated ? " · Value truncated in preview" : ""}`}
              >
                {cell?.value == null ? "" : String(cell.value)}
                {cell?.truncated ? "…" : ""}
              </span>
            );
          },
        }),
      ),
    ],
    [preview.rectangle.left, preview.rectangle.right],
  );

  return (
    <section className="viewer__grid workbook-grid" aria-label="Worksheet cell preview" inert={disabled}>
      <AgGridReact<PreviewRow>
        onGridReady={({ api }) => setGridApi(api)}
        theme={viewerTheme}
        rowData={rows}
        columnDefs={columns}
        defaultColDef={DEFAULT_PREVIEW_COLUMN}
        cellSelection={{ suppressMultiRanges: true }}
        suppressClipboardPaste
        suppressCutToClipboard
        processCellForClipboard={({ value }) => spreadsheetSafeClipboardValue(value)}
        onRangeSelectionChanged={({ api }) => {
          if (disabled || synchronizingSelection.current) return;
          const rectangle = _selectedRectangle(api, preview.rectangle);
          // Grid callbacks can arrive after the programmatic update has finished.
          if (_.isEqual(rectangle, clippedSelection)) return;
          if (rectangle) onSelect(rectangle);
        }}
      />
    </section>
  );
}

function _selectedRectangle(api: GridApi<PreviewRow>, window: CellRectangle): CellRectangle | null {
  const range = _.last(api.getCellRanges() ?? []);
  if (!range?.startRow || !range.endRow) return null;
  const columns = range.columns.map((column) => Number(column.getColId())).filter(Number.isFinite);
  if (!columns.length) return null;
  return {
    top: window.top + Math.min(range.startRow.rowIndex, range.endRow.rowIndex),
    bottom: window.top + Math.max(range.startRow.rowIndex, range.endRow.rowIndex),
    left: _.min(columns)!,
    right: _.max(columns)!,
  };
}

export { WorkbookGrid };
