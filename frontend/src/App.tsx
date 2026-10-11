import { useMemo, useRef, useState } from "react";
import {
  CustomFilterModule,
  InfiniteRowModelModule,
  ModuleRegistry,
  themeQuartz,
  type ColDef,
} from "ag-grid-community";
import { AgGridReact } from "ag-grid-react";
import dayjs from "dayjs";
import range from "lodash/range";
import { StringFilter } from "./StringFilter";
import { createApiDatasource } from "./apiDatasource";
import { loadExampleValues, type OrderRow } from "./exampleDatasource";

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

const statuses = ["active", "pending", "complete"];
const orders: OrderRow[] = range(1, 401).map((id) => ({
  id,
  status: id % 17 === 0 ? null : statuses[(id - 1) % statuses.length],
  amount: (12.5 + id * 7.25).toFixed(2),
  createdAt: dayjs("2026-09-29T12:30:00").add(id - 1, "hour").format("YYYY-MM-DD HH:mm"),
  note: id % 13 === 0 ? "Customer requested a corrected invoice after changing the shipping address." : `Example order ${id}`,
}));

const columns: ColDef<OrderRow>[] = [
  { field: "id", headerName: "ID", width: 90 },
  {
    field: "status",
    headerName: "Status",
    minWidth: 120,
    filter: { component: StringFilter },
    filterParams: { columnLabel: "Status", loadValues: () => loadExampleValues(orders, "status") },
  },
  { field: "amount", headerName: "Amount", minWidth: 120 },
  { field: "createdAt", headerName: "Created at", minWidth: 175 },
  {
    field: "note",
    headerName: "Note",
    minWidth: 240,
    flex: 2,
    filter: { component: StringFilter },
    filterParams: { columnLabel: "Note", loadValues: () => loadExampleValues(orders, "note") },
  },
];
const DEFAULT_COLUMN: ColDef<OrderRow> = { resizable: true, sortable: true, filter: false };

/** Render the example Parquet viewer with API-backed row blocks. */
export function App() {
  const [mode, setMode] = useState<ThemeMode>("dark");
  const [error, setError] = useState<string | null>(null);
  const [loading, setLoading] = useState(true);
  const gridRef = useRef<AgGridReact<OrderRow>>(null);
  const datasource = useMemo(() => createApiDatasource({ onError: setError, onLoading: setLoading }), []);

  return (
    <main className={`viewer viewer--${mode} ag-theme-mode`} data-ag-theme-mode={mode}>
      <header className="viewer__header">
        <div className="viewer__heading">
          <p className="viewer__eyebrow">EXAMPLE DATA</p>
          <h1>Orders</h1>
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
    </main>
  );
}
