/** Row and horizontal-column scroll-anchor tracking for AG Grid's infinite row model. */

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
type GridSize = { width: number; height: number };
type PositionTracking = "following" | "settling" | "preserving";

/**
 * Coordinate initial scroll restoration, resize preservation, and position reporting for an infinite grid.
 *
 * Expands row count on `firstDataRendered` when needed to scroll to
 * `initialPosition`, and switches to `"preserving"` on size changes (including
 * clamps before `onGridSizeChanged`) or `resize()`. Reopens `"following"` on
 * `interrupt()`, waits for loaded rows to settle after `scrollEnded()`, and
 * resets the anchor row to `0` (keeping column) on `resetRow()`.
 */
function useGridPosition({ initialPosition, onPositionChange, onViewportReady }: GridPositionOptions) {
  const [target] = useState(() =>
    initialPosition ? { row: initialPosition.row, column: initialPosition.column } : null,
  );
  const rendered = useRef(false);
  const ready = useRef(false);
  const interrupted = useRef(false);
  const tracking = useRef<PositionTracking>(target ? "preserving" : "following");
  const previous = useRef<GridPosition>(target ?? { row: 0, column: null });
  const gridSize = useRef<GridSize | null>(null);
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
    const size = _readGridSize(api);
    // Scroll clamping can arrive before AG Grid's resize callback.
    if (size && gridSize.current && !_.isEqual(gridSize.current, size)) tracking.current = "preserving";
    gridSize.current = size;
    const empty = api.getDisplayedRowCount() === 0;
    if (!rendered.current && !empty) return;
    const actual = empty ? { row: 0, column: null } : _readPosition(api);
    if (!actual) return;
    const position = !empty && tracking.current === "preserving" ? _availablePosition(api, previous.current) : actual;
    if (!_.isEqual(previous.current, position)) {
      previous.current = position;
      onPositionChange?.(position);
    }
    if (tracking.current === "settling") tracking.current = "preserving";
    if (!ready.current) {
      ready.current = true;
      onViewportReady?.();
    }
  }

  function interrupt(api?: GridApi<QueryRow>) {
    interrupted.current = true;
    tracking.current = "following";
    if (enabled && api) gridSize.current = _readGridSize(api);
  }

  function resize(api: GridApi<QueryRow>) {
    if (enabled && rendered.current && api.getDisplayedRowCount() > 0) {
      tracking.current = "preserving";
      _navigate(api, _availablePosition(api, previous.current));
      reportPosition(api);
    }
  }

  function scrollEnded(api: GridApi<QueryRow>) {
    if (!enabled) return;
    // The final row may still be loading when scrolling ends.
    if (tracking.current === "following") tracking.current = "settling";
    reportPosition(api);
    recoverPosition(api);
  }

  function recoverPosition(api: GridApi<QueryRow>) {
    if (!enabled || tracking.current !== "preserving") return;
    const actual = _readPosition(api);
    if (actual && !_.isEqual(actual, previous.current)) _navigate(api, _availablePosition(api, previous.current));
  }

  function resetRow() {
    if (!rendered.current) return;
    previous.current = { ...previous.current, row: 0 };
    tracking.current = "preserving";
  }

  return { firstDataRendered, reportPosition, interrupt, resize, scrollEnded, recoverPosition, resetRow };
}

function _readGridSize(api: GridApi<QueryRow>): GridSize | null {
  const grid = api.getGridElement();
  return grid ? { width: grid.clientWidth, height: grid.clientHeight } : null;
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
