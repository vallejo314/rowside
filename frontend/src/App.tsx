import { useCallback, useEffect, useRef, useState } from "react";
import { CellSelectionModule } from "@libregrid/cell-selection";
import { ClipboardModule } from "@libregrid/clipboard";
import {
  ColumnApiModule,
  CustomFilterModule,
  InfiniteRowModelModule,
  ModuleRegistry,
  RowApiModule,
  themeQuartz,
} from "ag-grid-community";
import { SqlEditor } from "./SqlEditor";
import { ExportStatus } from "./ExportStatus";
import { JsonResultView } from "./JsonResultView";
import { QueryGrid } from "./QueryGrid";
import { ResultArea } from "./ResultArea";
import { formatFileSize } from "./formatFileSize";
import { type GridState, type QueryRowBlock } from "./queryDatasource";
import { usePreparedExport } from "./usePreparedExport";
import { demoApi, EXPORT_FORMATS, type ExportFormat, type ViewerApi, type ViewerSourceInfo } from "./viewerApi";

ModuleRegistry.registerModules([
  InfiniteRowModelModule, CustomFilterModule, ColumnApiModule, RowApiModule, CellSelectionModule, ClipboardModule,
]);

type ThemeMode = "light" | "dark";
type ResultView = "table" | "json";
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

/** Render the selected file with SQL, result views, and export controls. */
export function App({ api = demoApi }: { api?: ViewerApi }) {
  const [mode, setMode] = useState<ThemeMode>("dark");
  const [resultView, setResultView] = useState<ResultView>("table");
  const [jsonOpened, setJsonOpened] = useState(false);
  const [gridState, setGridState] = useState<GridState>({ sorts: [], filters: {} });
  const [sourceInfo, setSourceInfo] = useState<ViewerSourceInfo | null>(null);
  const [sourceError, setSourceError] = useState<string | null>(null);
  const [startupError, setStartupError] = useState<string | null>(null);
  const [startupLoading, setStartupLoading] = useState(true);
  const [queryResult, setQueryResult] = useState<{ resultId: string; firstBlock: QueryRowBlock; version: number } | null>(null);
  const sourceRequest = useRef<AbortController | null>(null);
  const startupRequest = useRef<AbortController | null>(null);
  const gridStateRef = useRef(gridState);
  const exportFlow = usePreparedExport(api, queryResult?.resultId, gridState);

  /** Retry source identification without interrupting a working SQL result. */
  const refreshSource = useCallback(() => {
    sourceRequest.current?.abort();
    const controller = new AbortController();
    sourceRequest.current = controller;
    setSourceError(null);
    void api.fetchSource(controller.signal)
      .then((source) => {
        if (!controller.signal.aborted) setSourceInfo(source);
      })
      .catch((error: unknown) => {
        if (!controller.signal.aborted) {
          setSourceError(error instanceof Error ? error.message : "Could not load source details.");
        }
      })
      .finally(() => {
        if (sourceRequest.current === controller) sourceRequest.current = null;
      });
  }, [api]);

  useEffect(() => {
    refreshSource();
    return () => sourceRequest.current?.abort();
  }, [refreshSource]);

  useEffect(() => {
    const controller = new AbortController();
    startupRequest.current = controller;
    void api.fetchRun(DEFAULT_SQL, controller.signal)
      .then(({ result_id: resultId, block: firstBlock }) => {
        if (!controller.signal.aborted) {
          setQueryResult({ resultId, firstBlock, version: 1 });
        }
      })
      .catch((error: unknown) => {
        if (!controller.signal.aborted) {
          setStartupError(error instanceof Error ? error.message : "Could not load the query result.");
        }
      })
      .finally(() => {
        if (!controller.signal.aborted) setStartupLoading(false);
        if (startupRequest.current === controller) startupRequest.current = null;
      });
    return () => controller.abort();
  }, [api]);

  const updateGridState = useCallback((next: GridState) => {
    if (JSON.stringify(gridStateRef.current) === JSON.stringify(next)) return;
    gridStateRef.current = next;
    exportFlow.invalidate();
    setGridState(next);
  }, [exportFlow.invalidate]);

  /** Replace the active result only after Run succeeds. */
  const runQuery = useCallback(async (sql: string) => {
    if (!sourceInfo) refreshSource();
    startupRequest.current?.abort();
    startupRequest.current = null;
    exportFlow.invalidate();
    setStartupLoading(false);
    setStartupError(null);
    const { result_id: resultId, block: firstBlock } = await api.fetchRun(sql);
    const emptyGridState = { sorts: [], filters: {} };
    gridStateRef.current = emptyGridState;
    setGridState(emptyGridState);
    setQueryResult((current) => ({ resultId, firstBlock, version: (current?.version ?? 0) + 1 }));
  }, [api, exportFlow.invalidate, refreshSource, sourceInfo]);

  let sourceLabel = "LOCAL PARQUET DEMO";
  let sourceDescription = sourceError
    ? `${sourceError} Run the query to retry source details.`
    : "Loading local source…";
  if (sourceInfo?.kind === "slack_file") {
    sourceLabel = "SLACK FILE TEST";
    sourceDescription = "Downloaded from Slack for this local demo.";
  } else if (sourceInfo?.kind === "viewer_file") {
    const jsonLines = sourceInfo.reader.format === "json" && sourceInfo.reader.layout === "newline_delimited";
    sourceLabel = `SLACK ${jsonLines ? "JSON LINES" : sourceInfo.reader.format.toUpperCase()}`;
    sourceDescription = formatFileSize(sourceInfo.size_bytes);
  } else if (sourceInfo) {
    sourceLabel = "EXAMPLE DATA";
    sourceDescription = "400 generated orders · This preview does not read Slack files.";
  }

  return (
    <main className={`viewer viewer--${mode} ag-theme-mode`} data-ag-theme-mode={mode}>
      <header className="viewer__header">
        <div className="viewer__heading">
          <p className="viewer__eyebrow">{sourceLabel}</p>
          <h1>{sourceInfo?.filename ?? (sourceError ? "File Unavailable" : "Loading File…")}</h1>
          <p className="viewer__description">{sourceDescription}</p>
        </div>
        <div className="viewer__controls">
          <label className="viewer__select-control viewer__select-control--export">
            <select aria-label="Export query result" value="" disabled={!queryResult || exportFlow.exporting}
              onChange={(event) => void exportFlow.prepare(event.currentTarget.value as ExportFormat)}>
              <option value="" disabled>{exportFlow.exporting ? "Exporting…" : "Export..."}</option>
              {EXPORT_FORMATS.map(({ value, label }) => <option key={value} value={value}>{label}</option>)}
            </select>
          </label>
          <label className="viewer__select-control">
            <span className="viewer__control-label">View</span>
            <select value={resultView} disabled={!queryResult} onChange={(event) => {
              const next = event.target.value as ResultView;
              setResultView(next);
              if (next === "json") setJsonOpened(true);
            }}>
              <option value="table">Table</option>
              <option value="json">JSON</option>
            </select>
          </label>
          <label className="viewer__select-control">
            <span className="viewer__control-label">Theme</span>
            <select value={mode} onChange={(event) => setMode(event.target.value as ThemeMode)}>
              <option value="light">Light</option>
              <option value="dark">Dark</option>
            </select>
          </label>
        </div>
      </header>
      <SqlEditor mode={mode} initialSql={DEFAULT_SQL} onRun={runQuery} fetchSchema={api.fetchSchema} />
      <ResultArea feedback={(startupLoading || startupError || exportFlow.error) ? (
        <>
          {startupLoading && <p role="status">Loading data…</p>}
          {startupError && <p className="viewer__error" role="alert">{startupError} Run the query to retry.</p>}
          {exportFlow.error && <p className="viewer__error" role="alert">{exportFlow.error}</p>}
        </>
      ) : null}>
        {exportFlow.prepared && (
          <ExportStatus
            prepared={exportFlow.prepared}
            copied={exportFlow.copied}
            linkInputRef={exportFlow.linkInputRef}
            onCopy={() => void exportFlow.copyLink()}
          />
        )}
      </ResultArea>
      {queryResult && (
        <>
          <div className="viewer__result-pane" hidden={resultView !== "table"}>
            <QueryGrid key={queryResult.version} resultId={queryResult.resultId} firstBlock={queryResult.firstBlock} theme={viewerTheme} fetchRows={api.fetchRows} fetchValues={api.fetchValues} onGridStateChange={updateGridState} />
          </div>
          {jsonOpened && (
            <div className="viewer__result-pane" hidden={resultView !== "json"}>
              <JsonResultView key={`${queryResult.version}:${JSON.stringify(gridState)}`} resultId={queryResult.resultId} gridState={gridState} visible={resultView === "json"} fetchJson={api.fetchJson} />
            </div>
          )}
        </>
      )}
    </main>
  );
}
