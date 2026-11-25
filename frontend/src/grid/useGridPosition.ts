import _ from "lodash";
import { useRef, useState } from "react";
import type { GridApi } from "ag-grid-community";
import { INITIAL_ROW_BLOCK_SIZE, MAX_QUERY_ROWS, type QueryRow } from "../api/types";
import type { GridPosition } from "../viewer/types";

type GridPositionOptions = {
  initialPosition?: GridPosition | null;
  onPositionChange?: (position: GridPosition) => void;
  onViewportReady?: () => void;
};

/** Restore an infinite grid by row and column, then report changes after rows load. */
function useGridPosition({ initialPosition, onPositionChange, onViewportReady }: GridPositionOptions) {
  const [target] = useState(() =>
    initialPosition ? { row: initialPosition.row, column: initialPosition.column } : null,
  );
  const rendered = useRef(false);
  const ready = useRef(false);
  const interrupted = useRef(false);
  const preserveAnchor = useRef(Boolean(target));
  const previous = useRef<GridPosition>(target ?? { row: 0, column: null });
  const enabled = Boolean(initialPosition || onPositionChange || onViewportReady);

  function firstDataRendered(api: GridApi<QueryRow>) {
    if (enabled && target && !interrupted.current && api.getDisplayedRowCount() > 0) {
      const required = Math.min(MAX_QUERY_ROWS, target.row + INITIAL_ROW_BLOCK_SIZE * 2);
      if (api.getDisplayedRowCount() < required && !api.isLastRowIndexKnown()) api.setRowCount(required, false);
      _navigate(api, _availablePosition(api, target));
    }
    rendered.current = true;
    reportPosition(api);
  }

  function reportPosition(api: GridApi<QueryRow>) {
    if (!enabled) return;
    const empty = api.getDisplayedRowCount() === 0;
    if (!rendered.current && !empty) return;
    const actual = empty ? { row: 0, column: null } : _readPosition(api);
    if (!actual) return;
    const position = !empty && preserveAnchor.current ? _availablePosition(api, previous.current) : actual;
    if (!_.isEqual(previous.current, position)) {
      previous.current = position;
      onPositionChange?.(position);
    }
    if (!ready.current) {
      ready.current = true;
      onViewportReady?.();
    }
  }

  function interrupt() {
    interrupted.current = true;
    preserveAnchor.current = false;
  }

  function resize(api: GridApi<QueryRow>) {
    if (enabled && rendered.current && api.getDisplayedRowCount() > 0) {
      preserveAnchor.current = true;
      _navigate(api, _availablePosition(api, previous.current));
      reportPosition(api);
    }
  }

  function resetRow() {
    if (!rendered.current) return;
    previous.current = { ...previous.current, row: 0 };
    preserveAnchor.current = true;
  }

  return { firstDataRendered, reportPosition, interrupt, resize, resetRow };
}

function _availablePosition(api: GridApi<QueryRow>, target: GridPosition): GridPosition {
  return {
    row: Math.min(target.row, Math.max(0, api.getDisplayedRowCount() - 1)),
    column:
      target.column && api.getDisplayedCenterColumns().some((column) => column.getColId() === target.column)
        ? target.column
        : null,
  };
}

function _navigate(api: GridApi<QueryRow>, position: GridPosition): void {
  api.ensureIndexVisible(position.row, "top");
  if (position.column) api.ensureColumnVisible(position.column, "start");
}

function _readPosition(api: GridApi<QueryRow>): GridPosition | null {
  const rendered = api.getDisplayedRowAtIndex(api.getFirstDisplayedRowIndex());
  if (!rendered?.rowHeight) return null;
  // This grid has fixed-height rows; the first rendered index includes AG Grid's buffer.
  const row = Math.max(0, Math.floor(api.getVerticalPixelRange().top / rendered.rowHeight));
  if (!api.getDisplayedRowAtIndex(row)?.data) return null;
  const left = api.getHorizontalPixelRange().left;
  const column =
    left <= 0
      ? null
      : (api
          .getDisplayedCenterColumns()
          .find((item) => (item.getLeft() ?? 0) + item.getActualWidth() > left + 1)
          ?.getColId() ?? null);
  return { row, column };
}

export { useGridPosition };
