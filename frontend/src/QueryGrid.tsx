import { useMemo, useRef, useState, type KeyboardEvent } from "react";
import { type ColDef, type GridOptions } from "ag-grid-community";
import { AgGridReact } from "ag-grid-react";
import { StringFilter } from "./StringFilter";
import { fetchQueryValues } from "./apiMetadata";
import { createQueryDatasource, EXPIRED_RESULT_MESSAGE, fetchQueryRows, type FetchQueryRows, type GridState, type QueryRow, type QueryRowBlock } from "./queryDatasource";
import { copyIssue, MAX_COPY_ROWS, noticeAfterRangeChange, selectedRowCount, type CopyIssue } from "./rangeCopy";
import type { ValueOptionsResult } from "./filterTypes";

const GRID_BLOCK_SIZE = 50;
const GRID_CACHE_BLOCKS = Math.ceil(MAX_COPY_ROWS / GRID_BLOCK_SIZE) + 1; // Allow a range to start partway through a block.
const COPY_LIMIT_MESSAGE = `Select up to ${MAX_COPY_ROWS.toLocaleString()} rows to copy. For the whole result, use Export when it becomes available.`;
const COPY_UNLOADED_MESSAGE = "Copy was stopped; some selected rows are not loaded. Scroll through the range and try again.";

type QueryGridProps = {
  resultId: string;
  firstBlock: QueryRowBlock;
  theme: GridOptions<QueryRow>["theme"];
  fetchRows?: FetchQueryRows;
  fetchValues?: (resultId: string, column: string) => Promise<ValueOptionsResult>;
  onGridStateChange?: (state: GridState) => void;
};

/** Display arbitrary SQL result columns with paged reads from the active worker. */
export function QueryGrid({ resultId, firstBlock, theme, fetchRows = fetchQueryRows, fetchValues = fetchQueryValues, onGridStateChange }: QueryGridProps) {
  const [error, setError] = useState<string | null>(null);
  const [loading, setLoading] = useState(false);
  const [copyNoticeKind, setCopyNoticeKind] = useState<CopyIssue>(null);
  const gridRef = useRef<AgGridReact<QueryRow>>(null);
  const selectionKeyRef = useRef<string | null>(null);
  const columns = useMemo<ColDef<QueryRow>[]>(() => firstBlock.columns.map((column, index) => ({
    field: `c${index}`,
    colId: column.name,
    headerName: column.name,
    minWidth: 120,
    flex: 1,
    filter: column.data_type === "VARCHAR" ? { component: StringFilter } : false,
    filterParams: column.data_type === "VARCHAR"
      ? { columnLabel: column.name, loadValues: () => fetchValues(resultId, column.name) }
      : undefined,
  })), [firstBlock, resultId, fetchValues]);
  const datasource = useMemo(
    () => createQueryDatasource(resultId, firstBlock, setError, setLoading, fetchRows, onGridStateChange),
    [resultId, firstBlock, fetchRows, onGridStateChange],
  );

  function selectionKey() {
    const ranges = gridRef.current?.api.getCellRanges() ?? [];
    return JSON.stringify(ranges.map((range) => [
      range.startRow?.rowIndex, range.endRow?.rowIndex,
      range.columns.map((column) => column.getColId()),
    ]));
  }

  function updateCopyNotice() {
    const ranges = gridRef.current?.api.getCellRanges() ?? [];
    const nextKey = selectionKey();
    const changed = selectionKeyRef.current !== nextKey;
    selectionKeyRef.current = nextKey;
    setCopyNoticeKind((current) => noticeAfterRangeChange(current, changed, selectedRowCount(ranges)));
  }

  function guardCopy(event: KeyboardEvent<HTMLElement>) {
    if (!(event.ctrlKey || event.metaKey) || event.altKey || event.key.toLowerCase() !== "c") return;
    if (event.target instanceof Element && event.target.closest("input, textarea, [contenteditable]")) return;
    const api = gridRef.current?.api;
    if (!api) return;
    selectionKeyRef.current = selectionKey();
    const issue = copyIssue(api.getCellRanges() ?? [], (rowIndex) => Boolean(api.getDisplayedRowAtIndex(rowIndex)?.data));
    if (issue) {
      event.preventDefault();
      event.stopPropagation();
      setCopyNoticeKind(issue);
    } else {
      setCopyNoticeKind(null);
    }
  }

  const copyNotice = copyNoticeKind === "too_many" ? COPY_LIMIT_MESSAGE
    : copyNoticeKind === "unloaded" ? COPY_UNLOADED_MESSAGE : null;

  return (
    <>
      {error && (
        <p className="viewer__error" role="alert">
          {error}
          {error !== EXPIRED_RESULT_MESSAGE && (
            <button type="button" onClick={() => gridRef.current?.api.refreshInfiniteCache()}>Retry</button>
          )}
        </p>
      )}
      {copyNotice && <p className="viewer__error" role="alert">{copyNotice}</p>}
      <section className="viewer__grid" aria-label="SQL query result" onKeyDownCapture={guardCopy}>
        <AgGridReact<QueryRow>
          ref={gridRef}
          theme={theme}
          rowModelType="infinite"
          datasource={datasource}
          loading={loading}
          cacheBlockSize={GRID_BLOCK_SIZE}
          maxBlocksInCache={GRID_CACHE_BLOCKS}
          columnDefs={columns}
          defaultColDef={{ resizable: true, sortable: true, filter: false }}
          enableFilterHandlers
          cellSelection
          suppressClipboardPaste
          suppressCutToClipboard
          onRangeSelectionChanged={updateCopyNotice}
        />
      </section>
    </>
  );
}
