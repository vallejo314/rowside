/**
 * Infinite-scrolling AG Grid table wrapper with string filters, copy guards,
 * spreadsheet-safe clipboard escaping, and scroll-position tracking.
 */

import _ from "lodash";
import { useLayoutEffect, useMemo, useRef, useState, type KeyboardEvent } from "react";
import { type ColDef, type GridOptions, type GridApi, type StateUpdatedEvent } from "ag-grid-community";
import { AgGridReact } from "ag-grid-react";
import { Button } from "@mantine/core";
import { StringFilter } from "./StringFilter";
import { fetchQueryRows, fetchQueryValues } from "../api/demoApi";
import { createQueryDatasource } from "./queryDatasource";
import { GRID_RESULT_CHANGED_MESSAGE } from "./rowPage";
import { EXPIRED_RESULT_MESSAGE } from "../api/responses";
import {
  INITIAL_ROW_BLOCK_SIZE,
  type FetchQueryRows,
  type FetchValueOptions,
  type ResultViewState,
  type QueryRow,
  type QueryRowBlock,
} from "../api/types";
import { copyIssue, MAX_COPY_ROWS, noticeAfterRangeChange, selectedRowCount, type CopyIssue } from "./rangeCopy";
import { copyGridText, spreadsheetSafeClipboardValue } from "./clipboard";
import type { ColumnLayout, GridPosition } from "../viewer/types";
import { createInitialGridState, readResultViewState, readColumnLayout } from "./gridState";
import { useGridPosition } from "./useGridPosition";

type QueryGridProps = {
  resultId: string;
  firstBlock: QueryRowBlock;
  theme: GridOptions<QueryRow>["theme"];
  fetchRows?: FetchQueryRows;
  fetchValues?: FetchValueOptions;
  onResultViewStateChange?: (state: ResultViewState, authored: boolean) => void;
  initialGridState?: ResultViewState;
  firstBlockState?: ResultViewState;
  columnLayout?: ColumnLayout[];
  onColumnLayoutChange?: (columns: ColumnLayout[], authored: boolean) => void;
  initialPosition?: GridPosition | null;
  onPositionChange?: (position: GridPosition) => void;
  onViewportReady?: () => void;
};

const EMPTY_GRID: ResultViewState = { sorts: [], filters: {} };
const EMPTY_LAYOUT: ColumnLayout[] = [];
// Keep this reference stable while column resize events update the saved layout.
const DEFAULT_COLUMN: ColDef<QueryRow> = {
  resizable: true,
  sortable: true,
  filter: false,
  cellDataType: false,
  cellRendererParams: {
    // A finger press may start a pan; compatibility mouse events still select on a tap.
    suppressMouseEventHandling: ({ event }: { event: Event }) =>
      event.type === "touchstart" ||
      (event.type === "pointerdown" && "pointerType" in event && event.pointerType === "touch"),
  },
};

const GRID_CACHE_BLOCKS = Math.ceil(MAX_COPY_ROWS / INITIAL_ROW_BLOCK_SIZE) + 1; // Allow a range to start partway through a block.
const COPY_LIMIT_MESSAGE = `Select up to ${MAX_COPY_ROWS.toLocaleString()} rows to copy. Use Export Query Result for the full query result.`;
const COPY_UNLOADED_MESSAGE =
  "Copy was stopped; some selected rows are not loaded. Scroll through the range and try again.";
const COPY_BLOCKED_MESSAGE =
  "Copy was blocked by the browser. Allow clipboard access and try again, or use Export Query Result to download the result.";

/**
 * Render an AG Grid infinite table for `firstBlock`, remounting whenever `resultId` changes.
 *
 * Applies `initialGridState`, `columnLayout`, and `initialPosition` on mount
 * and reports sort/filter and column-layout updates with an `authored` flag.
 * Guards Ctrl/Cmd+C against selections over `MAX_COPY_ROWS` or unloaded rows.
 */
function QueryGrid(props: QueryGridProps) {
  return <ResultGrid key={props.resultId} {...props} />;
}

/** Fetch rows and observe user changes for one mounted result. */
function ResultGrid({
  resultId,
  firstBlock,
  theme,
  fetchRows = fetchQueryRows,
  fetchValues = fetchQueryValues,
  onResultViewStateChange,
  initialGridState = EMPTY_GRID,
  firstBlockState = EMPTY_GRID,
  columnLayout = EMPTY_LAYOUT,
  onColumnLayoutChange,
  initialPosition,
  onPositionChange,
  onViewportReady,
}: QueryGridProps) {
  const position = useGridPosition({ initialPosition, onPositionChange, onViewportReady });
  const nativeScrollEnd = "onscrollend" in document.documentElement;
  const [error, setError] = useState<string | null>(null);
  const [loading, setLoading] = useState(false);
  const [copyNoticeKind, setCopyNoticeKind] = useState<CopyIssue>(null);
  const [copyBlocked, setCopyBlocked] = useState(false);
  const gridRef = useRef<AgGridReact<QueryRow>>(null);
  const scrollTarget = useRef<HTMLElement | null>(null);
  const selectionKeyRef = useRef<string | null>(null);
  const copyAttemptRef = useRef(0);
  const columns = useMemo<ColDef<QueryRow>[]>(
    () =>
      firstBlock.columns.map((column, index) => ({
        field: `c${index}`,
        colId: column.name,
        headerName: column.name,
        minWidth: 120,
        initialFlex: 1,
        filter: column.data_type === "VARCHAR" ? { component: StringFilter } : false,
        filterParams:
          column.data_type === "VARCHAR"
            ? {
                resultId,
                columnLabel: column.name,
                loadValues: (signal?: AbortSignal) => fetchValues({ resultId, column: column.name }, signal),
              }
            : undefined,
      })),
    [firstBlock.columns, resultId, fetchValues],
  );
  const datasource = useMemo(
    () =>
      createQueryDatasource({
        resultId,
        firstBlock,
        onError: setError,
        onLoading: setLoading,
        fetchRows,
        firstBlockState,
      }),
    [resultId, firstBlock, fetchRows, firstBlockState],
  );
  const datasourceRef = useRef<typeof datasource | null>(null);
  useLayoutEffect(() => {
    datasourceRef.current = datasource;
    return () => {
      datasourceRef.current = null;
    };
  }, [datasource]);
  // AG Grid reads initialization once; observed layout updates must not replace it.
  const [initialState] = useState(() => createInitialGridState(initialGridState, columnLayout));

  function captureGridState(api: GridApi<QueryRow>, sources: StateUpdatedEvent<QueryRow>["sources"] = []) {
    const columnState = api.getColumnState();
    onResultViewStateChange?.(
      readResultViewState(api, columnState),
      sources.includes("sort") || sources.includes("filter"),
    );
    if (!onColumnLayoutChange) return;
    const layoutChanged = sources.some((source) =>
      ["columnOrder", "columnPinning", "columnSizing", "columnVisibility"].includes(source),
    );
    onColumnLayoutChange(readColumnLayout(columnState, firstBlock), layoutChanged);
  }

  function interruptPosition(target: EventTarget | null) {
    const api = gridRef.current?.api;
    scrollTarget.current =
      (target instanceof Element
        ? target.closest<HTMLElement>(
            ".ag-grid-viewport, .ag-body-horizontal-scroll-viewport, .ag-body-vertical-scroll-viewport",
          )
        : null) ??
      api?.getGridElement()?.querySelector<HTMLElement>(".ag-grid-viewport") ??
      null;
    position.interrupt(api);
  }

  function _selectionKey() {
    const ranges = gridRef.current?.api.getCellRanges() ?? [];
    return JSON.stringify(
      ranges.map((range) => [
        range.startRow?.rowIndex,
        range.endRow?.rowIndex,
        range.columns.map((column) => column.getColId()),
      ]),
    );
  }

  function _updateCopyNotice() {
    const ranges = gridRef.current?.api.getCellRanges() ?? [];
    const nextKey = _selectionKey();
    const changed = selectionKeyRef.current !== nextKey;
    selectionKeyRef.current = nextKey;
    if (changed) {
      copyAttemptRef.current += 1;
      setCopyBlocked(false);
    }
    setCopyNoticeKind((current) => noticeAfterRangeChange(current, changed, selectedRowCount(ranges)));
  }

  function _guardCopy(event: KeyboardEvent<HTMLElement>) {
    if (!(event.ctrlKey || event.metaKey) || event.altKey || event.key.toLowerCase() !== "c") return;
    if (event.target instanceof Element && event.target.closest("input, textarea, [contenteditable]")) return;
    const api = gridRef.current?.api;
    if (!api) return;
    setCopyBlocked(false);
    selectionKeyRef.current = _selectionKey();
    const issue = copyIssue(api.getCellRanges() ?? [], (rowIndex) =>
      Boolean(api.getDisplayedRowAtIndex(rowIndex)?.data),
    );
    if (issue) {
      event.preventDefault();
      event.stopPropagation();
      setCopyNoticeKind(issue);
    } else {
      setCopyNoticeKind(null);
    }
  }

  function _copyText({ data }: { data: string }) {
    const grid = gridRef.current;
    if (!grid) return;
    const attempt = ++copyAttemptRef.current;
    const selectionKey = _selectionKey();
    selectionKeyRef.current = selectionKey;
    const state = readResultViewState(grid.api);
    const isCurrent = () =>
      gridRef.current === grid &&
      datasourceRef.current === datasource &&
      !grid.api.isDestroyed() &&
      attempt === copyAttemptRef.current &&
      selectionKey === _selectionKey() &&
      _.isEqual(state, readResultViewState(grid.api));
    setCopyBlocked(false);
    void copyGridText(data, isCurrent).then((succeeded) => {
      if (isCurrent()) setCopyBlocked(!succeeded);
    });
  }

  const copyNotice =
    copyNoticeKind === "too_many" ? COPY_LIMIT_MESSAGE : copyNoticeKind === "unloaded" ? COPY_UNLOADED_MESSAGE : null;

  return (
    <>
      {error && (
        <p className="viewer__error" role="alert">
          {error}
          {error !== EXPIRED_RESULT_MESSAGE && error !== GRID_RESULT_CHANGED_MESSAGE && (
            <Button
              type="button"
              variant="subtle"
              size="xs"
              onClick={() => {
                datasource.resetErrors();
                gridRef.current?.api.refreshInfiniteCache();
              }}
            >
              Retry
            </Button>
          )}
        </p>
      )}
      {copyNotice && (
        <p className="viewer__error" role="alert">
          {copyNotice}
        </p>
      )}
      {copyBlocked && (
        <p className="viewer__error" role="alert">
          {COPY_BLOCKED_MESSAGE}
        </p>
      )}
      <section
        className="viewer__grid"
        aria-label="SQL query result"
        onPointerDownCapture={(event) => interruptPosition(event.target)}
        onPointerMoveCapture={(event) => {
          if (event.buttons !== 0) interruptPosition(event.target);
        }}
        onTouchMoveCapture={(event) => interruptPosition(event.target)}
        onWheelCapture={(event) => interruptPosition(event.target)}
        onScrollEndCapture={(event) => {
          // Synchronized scrollbar copies can finish before the user's scroll source.
          const api = gridRef.current?.api;
          if (api && event.target === scrollTarget.current) position.scrollEnded(api);
        }}
        onKeyDownCapture={(event) => {
          interruptPosition(event.target);
          _guardCopy(event);
        }}
      >
        <AgGridReact<QueryRow>
          ref={gridRef}
          theme={theme}
          rowModelType="infinite"
          datasource={datasource}
          initialState={initialState}
          onStateUpdated={({ api, sources }) => captureGridState(api, sources)}
          onFirstDataRendered={({ api }) => position.firstDataRendered(api)}
          onModelUpdated={({ api }) => position.reportPosition(api)}
          onBodyScroll={({ api }) => position.reportPosition(api)}
          onBodyScrollEnd={({ api }) => {
            // A delayed callback must not settle a newer gesture.
            if (nativeScrollEnd) position.recoverPosition(api);
            else position.scrollEnded(api);
          }}
          onGridSizeChanged={({ api }) => position.resize(api)}
          onSortChanged={position.resetRow}
          onFilterChanged={position.resetRow}
          loading={loading}
          cacheBlockSize={INITIAL_ROW_BLOCK_SIZE}
          maxBlocksInCache={GRID_CACHE_BLOCKS}
          columnDefs={columns}
          defaultColDef={DEFAULT_COLUMN}
          maintainColumnOrder
          enableFilterHandlers
          popupParent={document.body}
          cellSelection
          suppressClipboardPaste
          suppressCutToClipboard
          processCellForClipboard={({ value }) => spreadsheetSafeClipboardValue(value)}
          processHeaderForClipboard={({ column }) =>
            String(spreadsheetSafeClipboardValue(column.getColDef().headerName ?? column.getColId()))
          }
          sendToClipboard={_copyText}
          onRangeSelectionChanged={_updateCopyNotice}
        />
      </section>
    </>
  );
}

export { QueryGrid };
