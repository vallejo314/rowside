import { useMemo, useRef, useState } from "react";
import {
  CustomFilterModule,
  InfiniteRowModelModule,
  ModuleRegistry,
  themeQuartz,
  type ColDef,
} from "ag-grid-community";
import { AgGridReact } from "ag-grid-react";
import { SqlEditor } from "./SqlEditor";
import { QueryGrid } from "./QueryGrid";
import { StringFilter } from "./StringFilter";
import { createApiDatasource } from "./apiDatasource";
import { fetchExampleValues } from "./apiMetadata";
import type { OrderRow } from "./orderTypes";
import { fetchQueryRows, type QueryRowBlock } from "./queryDatasource";

ModuleRegistry.registerModules([InfiniteRowModelModule, CustomFilterModule]);

type ThemeMode = "light" | "dark";

const viewerTheme = themeQuartz.withParams({
  backgroundColor: "var(--viewer-surface)",
  foregroundColor: "var(--viewer-text)",
  borderColor: "var(--viewer-border)",
  browserColorScheme: "var(--viewer-color-scheme)",
  fontFamily: "var(--viewer-font-family)",
  fontSize: "var(--viewer-font-size)",
  spacing: "var(--viewer-space)",
});

const columns: ColDef<OrderRow>[] = [
  { field: "id", headerName: "ID" },
  {
    field: "status",
    headerName: "Status",
    filter: { component: StringFilter },
    filterParams: { columnLabel: "Status", loadValues: () => fetchExampleValues("status") },
  },
  { field: "amount", headerName: "Amount" },
  { field: "createdAt", headerName: "Created at" },
  {
    field: "note",
    headerName: "Note",
    filter: { component: StringFilter },
    filterParams: { columnLabel: "Note", loadValues: () => fetchExampleValues("note") },
  },
];
const DEFAULT_COLUMN: ColDef<OrderRow> = { resizable: true, sortable: true, filter: false, flex: 1, minWidth: 120 };

/** Render the example Parquet viewer with API-backed row blocks. */
export function App() {
  const [mode, setMode] = useState<ThemeMode>("dark");
  const [error, setError] = useState<string | null>(null);
  const [loading, setLoading] = useState(true);
  const [queryResult, setQueryResult] = useState<{ sql: string; firstBlock: QueryRowBlock; version: number } | null>(null);
  const gridRef = useRef<AgGridReact<OrderRow>>(null);
  const datasource = useMemo(() => createApiDatasource({ onError: setError, onLoading: setLoading }), []);

  async function runQuery(sql: string) {
    const firstBlock = await fetchQueryRows({ sql, start_row: 0, end_row: 50, sorts: [], filters: {} });
    setQueryResult((current) => ({ sql, firstBlock, version: (current?.version ?? 0) + 1 }));
  }

  return (
    <main className={`viewer viewer--${mode} ag-theme-mode`} data-ag-theme-mode={mode}>
      <header className="viewer__header">
        <div className="viewer__heading">
          <p className="viewer__eyebrow">EXAMPLE DATA</p>
          <h1>{queryResult ? "Query result" : "Orders"}</h1>
          <p className="viewer__description">400 example orders · This preview does not read Slack files.</p>
        </div>
        <label className="viewer__theme-control">
          Theme
          <select value={mode} onChange={(event) => setMode(event.target.value as ThemeMode)}>
            <option value="light">Light</option>
            <option value="dark">Dark</option>
          </select>
        </label>
      </header>
      <SqlEditor mode={mode} onRun={runQuery} />
      {queryResult ? (
        <QueryGrid key={queryResult.version} sql={queryResult.sql} firstBlock={queryResult.firstBlock} theme={viewerTheme} />
      ) : (
        <>
          {error && (
            <p className="viewer__error" role="alert">
              {error}
              <button type="button" onClick={() => gridRef.current?.api.refreshInfiniteCache()}>Retry</button>
            </p>
          )}
          <section className="viewer__grid" aria-label="Example orders table">
            <AgGridReact<OrderRow>
              ref={gridRef}
              theme={viewerTheme}
              rowModelType="infinite"
              datasource={datasource}
              loading={loading}
              cacheBlockSize={50}
              maxBlocksInCache={3}
              columnDefs={columns}
              defaultColDef={DEFAULT_COLUMN}
              enableFilterHandlers
            />
          </section>
        </>
      )}
    </main>
  );
}
