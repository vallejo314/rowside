import _ from "lodash";
import { useLayoutEffect, useMemo, useRef, useState, type KeyboardEvent } from "react";
import { type ColDef, type ColumnState, type GridOptions, type GridState, type GridApi } from "ag-grid-community";
import { AgGridReact } from "ag-grid-react";
import { Button } from "@mantine/core";
import { StringFilter } from "./StringFilter";
import { fetchQueryRows, fetchQueryValues } from "../api/demoApi";
import { createQueryDatasource, GRID_RESULT_CHANGED_MESSAGE } from "./queryDatasource";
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
import type { ColumnLayout } from "../viewer/types";

const EMPTY_GRID: ResultViewState = { sorts: [], filters: {} };
const EMPTY_LAYOUT: ColumnLayout[] = [];
// Keep this reference stable while column resize events update the saved layout.
const DEFAULT_COLUMN: ColDef<QueryRow> = { resizable: true, sortable: true, filter: false, cellDataType: false };

const GRID_CACHE_BLOCKS = Math.ceil(MAX_COPY_ROWS / INITIAL_ROW_BLOCK_SIZE) + 1; // Allow a range to start partway through a block.
const COPY_LIMIT_MESSAGE = `Select up to ${MAX_COPY_ROWS.toLocaleString()} rows to copy. Use Export Query Result for the full query result.`;
const COPY_UNLOADED_MESSAGE =
  "Copy was stopped; some selected rows are not loaded. Scroll through the range and try again.";
const COPY_BLOCKED_MESSAGE =
  "Copy was blocked by the browser. Allow clipboard access and try again, or use Export Query Result to download the result.";

type QueryGridProps = {
  resultId: string;
  firstBlock: QueryRowBlock;
  theme: GridOptions<QueryRow>["theme"];
  fetchRows?: FetchQueryRows;
  fetchValues?: FetchValueOptions;
  onResultViewStateChange?: (state: ResultViewState) => void;
  initialGridState?: ResultViewState;
  firstBlockState?: ResultViewState;
  columnLayout?: ColumnLayout[];
  onColumnLayoutChange?: (columns: ColumnLayout[]) => void;
};

/** Give each SQL result its own grid, initial view state, and feedback. */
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
}: QueryGridProps) {
  const [error, setError] = useState<string | null>(null);
  const [loading, setLoading] = useState(false);
  const [copyNoticeKind, setCopyNoticeKind] = useState<CopyIssue>(null);
  const [copyBlocked, setCopyBlocked] = useState(false);
  const gridRef = useRef<AgGridReact<QueryRow>>(null);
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
    () => createQueryDatasource(resultId, firstBlock, setError, setLoading, fetchRows, firstBlockState),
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
  const [initialState] = useState(() => _initialState(initialGridState, columnLayout));

  function captureGridState(api: GridApi<QueryRow>) {
    const columnState = api.getColumnState();
    onResultViewStateChange?.(_resultState(api, columnState));
    if (!onColumnLayoutChange) return;
    const types = new Map(firstBlock.columns.map((column) => [column.name, column.data_type]));
    onColumnLayoutChange(
      columnState.map((column) => ({
        column: column.colId,
        data_type: types.get(column.colId) ?? "",
        width: column.width ?? 120,
        flex: column.flex ?? null,
        hidden: column.hide ?? false,
        pinned: column.pinned === "right" ? "right" : column.pinned ? "left" : null,
      })),
    );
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
    const state = _resultState(grid.api);
    const isCurrent = () =>
      gridRef.current === grid &&
      datasourceRef.current === datasource &&
      !grid.api.isDestroyed() &&
      attempt === copyAttemptRef.current &&
      selectionKey === _selectionKey() &&
      _.isEqual(state, _resultState(grid.api));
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
      <section className="viewer__grid" aria-label="SQL query result" onKeyDownCapture={_guardCopy}>
        <AgGridReact<QueryRow>
          ref={gridRef}
          theme={theme}
          rowModelType="infinite"
          datasource={datasource}
          initialState={initialState}
          onStateUpdated={({ api }) => captureGridState(api)}
          loading={loading}
          cacheBlockSize={INITIAL_ROW_BLOCK_SIZE}
          maxBlocksInCache={GRID_CACHE_BLOCKS}
          columnDefs={columns}
          defaultColDef={DEFAULT_COLUMN}
          maintainColumnOrder
          enableFilterHandlers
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

function _initialState(grid: ResultViewState, layout: ColumnLayout[]): GridState {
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

function _resultState(api: GridApi<QueryRow>, columns: ColumnState[] = api.getColumnState()): ResultViewState {
  return {
    sorts: columns
      .filter((column) => column.sort === "asc" || column.sort === "desc")
      .sort((a, b) => (a.sortIndex ?? 0) - (b.sortIndex ?? 0))
      .map((column) => ({ column: column.colId, direction: column.sort as "asc" | "desc" })),
    filters: structuredClone(api.getFilterModel()) as ResultViewState["filters"],
  };
}

export { QueryGrid };
