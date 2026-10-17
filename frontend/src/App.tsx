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
import { JsonResultView } from "./JsonResultView";
import { QueryGrid } from "./QueryGrid";
import { formatFileSize } from "./formatFileSize";
import { type GridState, type QueryRowBlock } from "./queryDatasource";
import { demoApi, type ViewerApi, type ViewerSourceInfo } from "./viewerApi";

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

/** Render the selected file through the shared SQL editor and grid. */
export function App({ api = demoApi }: { api?: ViewerApi }) {
  const [mode, setMode] = useState<ThemeMode>("dark");
  const [resultView, setResultView] = useState<ResultView>("table");
  const [jsonOpened, setJsonOpened] = useState(false);
  const [gridState, setGridState] = useState<GridState>({ sorts: [], filters: {} });
  const [sourceInfo, setSourceInfo] = useState<ViewerSourceInfo | null>(null);
  const [sourceError, setSourceError] = useState<string | null>(null);
  const [startupError, setStartupError] = useState<string | null>(null);
  const [startupLoading, setStartupLoading] = useState(true);
  const [exporting, setExporting] = useState(false);
  const [exportError, setExportError] = useState<string | null>(null);
  const [preparedCsv, setPreparedCsv] = useState<{ url: string; stateKey: string } | null>(null);
  const [copiedExportLink, setCopiedExportLink] = useState(false);
  const [queryResult, setQueryResult] = useState<{ resultId: string; firstBlock: QueryRowBlock; version: number } | null>(null);
  const sourceRequest = useRef<AbortController | null>(null);
  const startupRequest = useRef<AbortController | null>(null);
  const exportRequest = useRef<AbortController | null>(null);
  const exportLinkInput = useRef<HTMLInputElement>(null);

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

  useEffect(() => () => exportRequest.current?.abort(), []);

  const updateGridState = useCallback((next: GridState) => {
    setGridState((current) => JSON.stringify(current) === JSON.stringify(next) ? current : next);
  }, []);

  /** Replace the active result only after Run succeeds. */
  const runQuery = useCallback(async (sql: string) => {
    if (!sourceInfo) refreshSource();
    startupRequest.current?.abort();
    startupRequest.current = null;
    exportRequest.current?.abort();
    exportRequest.current = null;
    setExporting(false);
    setExportError(null);
    setPreparedCsv(null);
    setCopiedExportLink(false);
    setStartupLoading(false);
    setStartupError(null);
    const { result_id: resultId, block: firstBlock } = await api.fetchRun(sql);
    setGridState({ sorts: [], filters: {} });
    setQueryResult((current) => ({ resultId, firstBlock, version: (current?.version ?? 0) + 1 }));
  }, [api, refreshSource, sourceInfo]);

  const exportStateKey = JSON.stringify([queryResult?.resultId, gridState]);

  useEffect(() => {
    if (preparedCsv && preparedCsv.stateKey !== exportStateKey) {
      setPreparedCsv(null);
      setCopiedExportLink(false);
    }
  }, [exportStateKey, preparedCsv]);

  const exportCsv = useCallback(async () => {
    if (!queryResult || exportRequest.current) return;
    const controller = new AbortController();
    exportRequest.current = controller;
    setExporting(true);
    setExportError(null);
    setCopiedExportLink(false);
    try {
      const path = await api.fetchCsv(queryResult.resultId, gridState, controller.signal);
      if (controller.signal.aborted) return;
      if (!path.startsWith("/api/") || path.startsWith("//")) throw new Error("Invalid CSV download link.");
      setPreparedCsv({ url: new URL(path, window.location.href).href, stateKey: exportStateKey });
    } catch (error) {
      if (!controller.signal.aborted) {
        setExportError(error instanceof Error ? error.message : "Could not export CSV.");
      }
    } finally {
      if (exportRequest.current === controller) {
        exportRequest.current = null;
        setExporting(false);
      }
    }
  }, [api, exportStateKey, gridState, queryResult]);

  const copyExportLink = useCallback(async () => {
    if (!preparedCsv || !exportLinkInput.current) return;
    const input = exportLinkInput.current;
    input.focus();
    input.select();
    let copied = false;
    try {
      copied = document.execCommand("copy");
    } catch {
      copied = false;
    }
    if (!copied && navigator.clipboard?.writeText) {
      try {
        await navigator.clipboard.writeText(preparedCsv.url);
        copied = true;
      } catch {
        copied = false;
      }
    }
    if (copied) {
      setCopiedExportLink(true);
      setExportError(null);
    } else {
      input.focus();
      input.select();
      setExportError("Automatic copy was blocked. The link is selected; press Ctrl+C, then paste it into a browser tab.");
    }
  }, [preparedCsv]);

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
          <button className="viewer__export" type="button" disabled={!queryResult || exporting} onClick={() => void exportCsv()}>
            {exporting ? "Exporting…" : "Export CSV"}
          </button>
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
      {startupLoading && <p role="status">Loading data…</p>}
      {startupError && <p className="viewer__error" role="alert">{startupError} Run the query to retry.</p>}
      {exportError && <p className="viewer__error" role="alert">{exportError}</p>}
      {preparedCsv?.stateKey === exportStateKey && (
        <p className="viewer__export-ready" role="status">
          {copiedExportLink ? "Link copied. Paste it into a browser tab within two minutes." : "CSV ready for two minutes. Copy the link and paste it into a browser tab."}
          <input
            ref={exportLinkInput}
            className="viewer__export-url"
            type="text"
            readOnly
            value={preparedCsv.url}
            aria-label="CSV download link"
            onFocus={(event) => event.currentTarget.select()}
          />
          <button type="button" onClick={() => void copyExportLink()}>Copy link</button>
        </p>
      )}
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
