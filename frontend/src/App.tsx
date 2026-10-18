import { useCallback, useEffect, useRef, useState } from "react";
import { viewerTheme } from "./grid/gridSetup";
import { SqlEditor } from "./sql/SqlEditor";
import { ExportStatus } from "./export/ExportStatus";
import { JsonResultView } from "./json/JsonResultView";
import { QueryGrid } from "./grid/QueryGrid";
import { ResultArea } from "./ResultArea";
import { formatFileSize } from "./formatFileSize";
import { type ResultViewState, type QueryRowBlock } from "./api/contracts";
import { usePreparedExport } from "./export/usePreparedExport";
import { demoApi } from "./api/demoApi";
import { EXPORT_FORMATS, type ExportFormat, type ViewerApi, type ViewerSourceInfo } from "./api/contracts";
import { WorkbookPicker } from "./workbook/WorkbookPicker";
import { rangeAddress } from "./workbook/ranges";
import type { WorkbookDataset } from "./workbook/contracts";

type ThemeMode = "light" | "dark";
type ResultView = "table" | "json";
const DEFAULT_SQL = "SELECT * FROM data";

/** Render the selected file with SQL, result views, and export controls. */
export function App({ api = demoApi }: { api?: ViewerApi }) {
  const [mode, setMode] = useState<ThemeMode>("dark");
  const [resultView, setResultView] = useState<ResultView>("table");
  const [jsonOpened, setJsonOpened] = useState(false);
  const [gridState, setGridState] = useState<ResultViewState>({ sorts: [], filters: {} });
  const [sourceInfo, setSourceInfo] = useState<ViewerSourceInfo | null>(null);
  const [sourceError, setSourceError] = useState<string | null>(null);
  const [startupError, setStartupError] = useState<string | null>(null);
  const [startupLoading, setStartupLoading] = useState(true);
  const [dataset, setDataset] = useState<WorkbookDataset | null>(null);
  const [selectionRevision, setSelectionRevision] = useState(0);
  const [choosing, setChoosing] = useState(false);
  const [queryResult, setQueryResult] = useState<{
    resultId: string;
    firstBlock: QueryRowBlock;
  } | null>(null);
  const sourceRequest = useRef<AbortController | null>(null);
  const startupRequest = useRef<AbortController | null>(null);
  const runRequest = useRef<AbortController | null>(null);
  const queryAttempt = useRef(0);
  const changeDatasetButton = useRef<HTMLButtonElement>(null);
  const restoreDatasetFocus = useRef(false);
  const gridStateRef = useRef(gridState);
  const exportFlow = usePreparedExport(api, queryResult?.resultId, gridState);
  const invalidateExport = exportFlow.invalidate;
  const isWorkbook =
    sourceInfo?.kind === "viewer_file"
      ? sourceInfo.reader.format === "xlsx"
      : Boolean(sourceInfo?.filename.toLowerCase().endsWith(".xlsx"));
  const selectingWorkbook = isWorkbook && (choosing || !dataset);
  const fetchSchema = useCallback(
    (signal?: AbortSignal) => api.fetchSchema(signal, dataset?.dataset_id),
    [api, dataset?.dataset_id],
  );

  /** Retry source identification without interrupting a working SQL result. */
  const refreshSource = useCallback(() => {
    sourceRequest.current?.abort();
    const controller = new AbortController();
    sourceRequest.current = controller;
    void api
      .fetchSource(controller.signal)
      .then((source) => {
        if (!controller.signal.aborted) setSourceInfo(source);
      })
      .catch((error: unknown) => {
        if (!controller.signal.aborted) {
          setSourceError(error instanceof Error ? error.message : "Could not load source details.");
          setStartupLoading(false);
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
    if (!sourceInfo || (isWorkbook && (!dataset || dataset.row_count > 100_000))) return;
    const controller = new AbortController();
    const attempt = ++queryAttempt.current;
    startupRequest.current = controller;
    void api
      .fetchRun(DEFAULT_SQL, controller.signal, dataset?.dataset_id)
      .then(({ result_id: resultId, block: firstBlock }) => {
        if (!controller.signal.aborted && queryAttempt.current === attempt) {
          setQueryResult({ resultId, firstBlock });
        }
      })
      .catch((error: unknown) => {
        if (!controller.signal.aborted && queryAttempt.current === attempt) {
          setStartupError(error instanceof Error ? error.message : "Could not load the query result.");
        }
      })
      .finally(() => {
        if (!controller.signal.aborted && queryAttempt.current === attempt) setStartupLoading(false);
        if (startupRequest.current === controller) startupRequest.current = null;
      });
    return () => controller.abort();
  }, [api, sourceInfo, isWorkbook, dataset]);

  useEffect(() => () => runRequest.current?.abort(), []);

  useEffect(() => {
    if (!selectingWorkbook && restoreDatasetFocus.current) {
      restoreDatasetFocus.current = false;
      changeDatasetButton.current?.focus();
    }
  }, [selectingWorkbook]);

  const updateResultViewState = useCallback(
    (next: ResultViewState) => {
      if (JSON.stringify(gridStateRef.current) === JSON.stringify(next)) return;
      gridStateRef.current = next;
      invalidateExport();
      setGridState(next);
    },
    [invalidateExport],
  );

  /** Replace the active result only after Run succeeds. */
  const runQuery = useCallback(
    async (sql: string) => {
      if (!sourceInfo) {
        setSourceError(null);
        refreshSource();
      }
      startupRequest.current?.abort();
      startupRequest.current = null;
      const attempt = ++queryAttempt.current;
      const controller = new AbortController();
      runRequest.current = controller;
      invalidateExport();
      setStartupLoading(false);
      setStartupError(null);
      const { result_id: resultId, block: firstBlock } = await api.fetchRun(
        sql,
        controller.signal,
        dataset?.dataset_id,
      );
      if (controller.signal.aborted || queryAttempt.current !== attempt) return;
      const emptyResultViewState = { sorts: [], filters: {} };
      gridStateRef.current = emptyResultViewState;
      setGridState(emptyResultViewState);
      setQueryResult({ resultId, firstBlock });
    },
    [api, invalidateExport, refreshSource, sourceInfo, dataset?.dataset_id],
  );

  const selectDataset = useCallback(
    (next: WorkbookDataset) => {
      ++queryAttempt.current;
      startupRequest.current?.abort();
      runRequest.current?.abort();
      invalidateExport();
      setDataset(next);
      setSelectionRevision((current) => current + 1);
      setChoosing(false);
      setQueryResult(null);
      const emptyState = { sorts: [], filters: {} };
      gridStateRef.current = emptyState;
      setGridState(emptyState);
      setResultView("table");
      setJsonOpened(false);
      setStartupError(null);
      setStartupLoading(next.row_count <= 100_000);
    },
    [invalidateExport],
  );

  let sourceLabel = "FILE VIEWER";
  let sourceDescription = sourceError ? "Use Retry Source to load the file details." : "Loading source details…";
  if (sourceInfo?.kind === "slack_file") {
    sourceLabel = "SLACK FILE TEST";
    sourceDescription = "Downloaded from Slack for this local demo.";
  } else if (sourceInfo?.kind === "viewer_file") {
    const jsonLines = sourceInfo.reader.format === "json" && sourceInfo.reader.layout === "newline_delimited";
    sourceLabel = `SLACK ${jsonLines ? "JSON LINES" : sourceInfo.reader.format.toUpperCase()}`;
    sourceDescription = formatFileSize(sourceInfo.size_bytes);
  } else if (sourceInfo) {
    sourceLabel = isWorkbook ? "EXAMPLE WORKBOOK" : "EXAMPLE DATA";
    sourceDescription = isWorkbook
      ? "Generated workbook · Choose a Table or cell range."
      : "400 generated orders · This preview does not read Slack files.";
  }

  return (
    <main
      className={`viewer viewer--${mode}${selectingWorkbook ? " viewer--choosing" : ""} ag-theme-mode`}
      data-ag-theme-mode={mode}
    >
      <header className="viewer__header">
        <div className="viewer__heading">
          <p className="viewer__eyebrow">{sourceLabel}</p>
          <h1>{sourceInfo?.filename ?? (sourceError ? "File Unavailable" : "Loading File…")}</h1>
          <p className="viewer__description">{sourceDescription}</p>
        </div>
        <div className="viewer__controls">
          <label className="viewer__select-control viewer__select-control--export">
            <select
              aria-label="Export Query Result"
              value=""
              disabled={selectingWorkbook || !queryResult || exportFlow.exporting}
              onChange={(event) => void exportFlow.prepare(event.currentTarget.value as ExportFormat)}
            >
              <option value="" disabled>
                {exportFlow.exporting ? "Exporting…" : "Export Query Result"}
              </option>
              {EXPORT_FORMATS.map(({ value, label }) => (
                <option key={value} value={value}>
                  {label}
                </option>
              ))}
            </select>
          </label>
          <label className="viewer__select-control">
            <span className="viewer__control-label">View</span>
            <select
              value={resultView}
              disabled={!queryResult}
              onChange={(event) => {
                const next = event.target.value as ResultView;
                setResultView(next);
                if (next === "json") setJsonOpened(true);
              }}
            >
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
      {sourceError && (
        <p className="viewer__error" role="alert">
          {sourceError}{" "}
          <button
            onClick={() => {
              setSourceError(null);
              refreshSource();
            }}
          >
            Retry Source
          </button>
        </p>
      )}
      {selectingWorkbook && api.workbook && (
        <WorkbookPicker
          api={api.workbook}
          onSelect={selectDataset}
          onCancel={
            dataset
              ? () => {
                  restoreDatasetFocus.current = true;
                  setChoosing(false);
                }
              : undefined
          }
        />
      )}
      {selectingWorkbook && !api.workbook && (
        <p className="viewer__error" role="alert">
          Workbook selection is unavailable. Reload the viewer.
        </p>
      )}
      {isWorkbook && dataset && !selectingWorkbook && (
        <>
          <div className="workbook-summary">
            <strong>
              {dataset.sheet_name}!{rangeAddress(dataset.rectangle)}
            </strong>
            <span>{dataset.row_count.toLocaleString()} data rows</span>
            <button ref={changeDatasetButton} onClick={() => setChoosing(true)}>
              Change Dataset
            </button>
          </div>
          {dataset.warnings.map((warning) => (
            <p className="workbook-notice" key={warning}>
              {warning}
            </p>
          ))}
          {dataset.row_count > 100_000 && !queryResult && (
            <p role="status">
              Selection imported. Add WHERE, an aggregation, or LIMIT to return at most 100,000 rows, then run the
              query.
            </p>
          )}
        </>
      )}
      {sourceInfo && (!isWorkbook || dataset) && (
        <div className="viewer__sql-slot" hidden={selectingWorkbook}>
          <SqlEditor
            key={`${dataset?.dataset_id ?? "file"}:${selectionRevision}`}
            mode={mode}
            initialSql={DEFAULT_SQL}
            focusOnMount={isWorkbook}
            onRun={runQuery}
            fetchSchema={fetchSchema}
          />
        </div>
      )}
      <ResultArea
        feedback={
          !selectingWorkbook && (startupLoading || startupError || exportFlow.error) ? (
            <>
              {startupLoading && <p role="status">Loading data…</p>}
              {startupError && (
                <p className="viewer__error" role="alert">
                  {startupError} Run the query to retry.
                </p>
              )}
              {exportFlow.error && (
                <p className="viewer__error" role="alert">
                  {exportFlow.error}
                </p>
              )}
            </>
          ) : null
        }
      >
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
          <div className="viewer__result-pane" hidden={selectingWorkbook || resultView !== "table"}>
            <QueryGrid
              key={queryResult.resultId}
              resultId={queryResult.resultId}
              firstBlock={queryResult.firstBlock}
              theme={viewerTheme}
              fetchRows={api.fetchRows}
              fetchValues={api.fetchValues}
              onResultViewStateChange={updateResultViewState}
            />
          </div>
          {jsonOpened && (
            <div className="viewer__result-pane" hidden={selectingWorkbook || resultView !== "json"}>
              <JsonResultView
                key={`${queryResult.resultId}:${JSON.stringify(gridState)}`}
                resultId={queryResult.resultId}
                gridState={gridState}
                visible={!selectingWorkbook && resultView === "json"}
                fetchJson={api.fetchJson}
              />
            </div>
          )}
        </>
      )}
    </main>
  );
}
