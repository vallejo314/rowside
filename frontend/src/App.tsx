import { useEffect, useRef, useState } from "react";
import {
  CustomFilterModule,
  InfiniteRowModelModule,
  ModuleRegistry,
  themeQuartz,
} from "ag-grid-community";
import { SqlEditor } from "./SqlEditor";
import { QueryGrid } from "./QueryGrid";
import { fetchQueryRows, type QueryRowBlock } from "./queryDatasource";

ModuleRegistry.registerModules([InfiniteRowModelModule, CustomFilterModule]);

type ThemeMode = "light" | "dark";
const DEFAULT_SQL = "SELECT * FROM data";

const viewerTheme = themeQuartz.withParams({
  backgroundColor: "var(--viewer-surface)",
  foregroundColor: "var(--viewer-text)",
  borderColor: "var(--viewer-border)",
  browserColorScheme: "var(--viewer-color-scheme)",
  fontFamily: "var(--viewer-font-family)",
  fontSize: "var(--viewer-font-size)",
  spacing: "var(--viewer-space)",
});

/** Render example Parquet results through the SQL editor and column-driven grid. */
export function App() {
  const [mode, setMode] = useState<ThemeMode>("dark");
  const [startupError, setStartupError] = useState<string | null>(null);
  const [startupLoading, setStartupLoading] = useState(true);
  const [queryResult, setQueryResult] = useState<{ sql: string; firstBlock: QueryRowBlock; version: number } | null>(null);
  const startupRequest = useRef<AbortController | null>(null);

  useEffect(() => {
    const controller = new AbortController();
    startupRequest.current = controller;
    void fetchQueryRows({ sql: DEFAULT_SQL, start_row: 0, end_row: 50, sorts: [], filters: {} }, controller.signal)
      .then((firstBlock) => {
        if (!controller.signal.aborted) {
          setQueryResult({ sql: DEFAULT_SQL, firstBlock, version: 1 });
        }
      })
      .catch((error: unknown) => {
        if (!controller.signal.aborted) {
          setStartupError(error instanceof Error ? error.message : "Could not load example data.");
        }
      })
      .finally(() => {
        if (!controller.signal.aborted) setStartupLoading(false);
        if (startupRequest.current === controller) startupRequest.current = null;
      });
    return () => controller.abort();
  }, []);

  async function runQuery(sql: string) {
    startupRequest.current?.abort();
    startupRequest.current = null;
    setStartupLoading(false);
    setStartupError(null);
    const firstBlock = await fetchQueryRows({ sql, start_row: 0, end_row: 50, sorts: [], filters: {} });
    setQueryResult((current) => ({ sql, firstBlock, version: (current?.version ?? 0) + 1 }));
  }

  return (
    <main className={`viewer viewer--${mode} ag-theme-mode`} data-ag-theme-mode={mode}>
      <header className="viewer__header">
        <div className="viewer__heading">
          <p className="viewer__eyebrow">EXAMPLE DATA</p>
          <h1>Query result</h1>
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
      <SqlEditor mode={mode} initialSql={DEFAULT_SQL} onRun={runQuery} />
      {startupLoading && <p role="status">Loading example data…</p>}
      {startupError && <p className="viewer__error" role="alert">{startupError} Run the query to retry.</p>}
      {queryResult && <QueryGrid key={queryResult.version} sql={queryResult.sql} firstBlock={queryResult.firstBlock} theme={viewerTheme} />}
    </main>
  );
}
