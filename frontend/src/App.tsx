import { useCallback, useEffect, useMemo, useRef, useState, useSyncExternalStore, type ReactNode } from "react";
import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { viewerTheme } from "./grid/gridSetup";
import { SqlEditor } from "./sql/SqlEditor";
import { ExportStatus } from "./export/ExportStatus";
import { JsonResultView } from "./json/JsonResultView";
import { QueryGrid } from "./grid/QueryGrid";
import { ResultArea } from "./ResultArea";
import { formatFileSize } from "./formatFileSize";
import { usePreparedExport } from "./export/usePreparedExport";
import { demoApi } from "./api/demoApi";
import { EXPORT_FORMATS, type ExportFormat, type ViewerApi, type ViewerSourceInfo } from "./api/contracts";
import { WorkbookPicker } from "./workbook/WorkbookPicker";
import { rangeAddress } from "./workbook/ranges";
import { DEFAULT_SQL, ViewerController } from "./viewer/ViewerController";
import { useStoredViewer } from "./viewer/useStoredViewer";
import { SavedViews } from "./viewer/SavedViews";
import type { ColumnLayout } from "./viewer/contracts";

type ThemeMode = "light" | "dark";
type ResultView = "table" | "json";

/** Render the selected file with SQL, result views, and export controls. */
export function App({ api = demoApi }: { api?: ViewerApi }) {
  return <ViewerSession key={api.state?.sessionKey} api={api} />;
}

function ViewerSession({ api }: { api: ViewerApi }) {
  const [client] = useState(() => new QueryClient());
  useEffect(() => () => client.clear(), [client]);
  return (
    <QueryClientProvider client={client}>
      <ViewerApp key={api.state?.sessionKey} api={api} />
    </QueryClientProvider>
  );
}

function ViewerApp({ api }: { api: ViewerApi }) {
  const viewer = useMemo(() => new ViewerController(api), [api]);
  const state = useSyncExternalStore(viewer.subscribe, viewer.getSnapshot);
  const {
    sqlDraft,
    queryResult,
    dataset,
    grid: gridState,
    resultView,
    choosingDataset: choosing,
    startupError,
  } = state;
  const stored = useStoredViewer(api.state);
  const viewBusy = state.operation !== null && state.operation !== "run";
  const [themeDraft, setThemeDraft] = useState<ThemeMode | null>(null);
  const mode = themeDraft ?? stored.data?.preferences.theme ?? "dark";
  const [jsonOpened, setJsonOpened] = useState(false);
  const [sourceInfo, setSourceInfo] = useState<ViewerSourceInfo | null>(null);
  const [sourceError, setSourceError] = useState<string | null>(null);
  const [selectionRevision, setSelectionRevision] = useState(0);
  const sourceRequest = useRef<AbortController | null>(null);
  const changeDatasetButton = useRef<HTMLButtonElement>(null);
  const restoreDatasetFocus = useRef(false);
  const exportFlow = usePreparedExport(api, queryResult?.resultId, gridState);
  const invalidateExport = exportFlow.invalidate;
  const fileId = stored.data?.scope.file_id;
  const savePreferences = stored.savePreferences.mutate;
  const persistedTheme = stored.data?.preferences.theme;
  const initialViewStarted = useRef(false);

  useEffect(() => {
    if (fileId) viewer.bindSource(fileId);
  }, [fileId, viewer]);
  useEffect(() => {
    if (initialViewStarted.current || (api.state && !stored.data)) return;
    initialViewStarted.current = true;
    void viewer.initializeView(stored.data?.initial_view ?? null);
  }, [api.state, stored.data, viewer]);
  useEffect(() => {
    if (!api.state || !persistedTheme || mode === persistedTheme) return;
    const timer = setTimeout(() => savePreferences(mode), 400);
    return () => clearTimeout(timer);
  }, [api.state, mode, persistedTheme, savePreferences]);
  useEffect(() => {
    invalidateExport();
  }, [state.operation, queryResult?.resultId, gridState, invalidateExport]);
  const isWorkbook =
    sourceInfo?.kind === "viewer_file"
      ? sourceInfo.reader.format === "xlsx"
      : Boolean(sourceInfo?.filename.toLowerCase().endsWith(".xlsx"));
  const selectingWorkbook = isWorkbook && (choosing || !dataset);
  const startupLoading =
    !queryResult &&
    !sourceError &&
    !stored.error &&
    !startupError &&
    state.operation !== "restore" &&
    (!sourceInfo || state.operation === "run" || !state.initialViewResolved);
  const observeGridState = useCallback(
    (grid: typeof gridState) => viewer.observeGridState(grid, state.gridGeneration, queryResult!.resultId),
    [viewer, state.gridGeneration, queryResult],
  );
  const observeColumnLayout = useCallback(
    (columns: ColumnLayout[]) => viewer.observeColumnLayout(columns, state.gridGeneration, queryResult!.resultId),
    [viewer, state.gridGeneration, queryResult],
  );
  const fetchSchema = useCallback(
    (signal?: AbortSignal) => api.fetchSchema(signal, dataset?.dataset_id),
    [api, dataset?.dataset_id],
  );
  const workbookApi = useMemo(
    () =>
      api.workbook && {
        ...api.workbook,
        select: async (selection: Parameters<typeof viewer.importDataset>[0]) => {
          const outcome = await viewer.importDataset(selection);
          if (outcome.status !== "success")
            throw new Error(outcome.status === "error" ? outcome.message : "Selection was cancelled.");
          return viewer.getSnapshot().dataset!;
        },
      },
    [api.workbook, viewer],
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
    if (
      !sourceInfo ||
      !state.initialViewResolved ||
      viewer.getSnapshot().startupError ||
      (isWorkbook && (!dataset || dataset.row_count > 100_000)) ||
      viewer.getSnapshot().queryResult ||
      (viewer.getSnapshot().operation !== null && viewer.getSnapshot().operation !== "run")
    )
      return;
    const controller = new AbortController();
    void viewer.loadDefaultQuery(controller.signal);
    return () => controller.abort();
  }, [viewer, sourceInfo, isWorkbook, dataset, state.initialViewResolved]);

  useEffect(() => () => viewer.disconnect(), [viewer]);

  useEffect(() => {
    if (!selectingWorkbook && restoreDatasetFocus.current) {
      restoreDatasetFocus.current = false;
      changeDatasetButton.current?.focus();
    }
  }, [selectingWorkbook]);

  /** Replace the active result only after Run succeeds. */
  const runQuery = useCallback(
    async (sql: string) => {
      if (!sourceInfo) {
        setSourceError(null);
        refreshSource();
      }
      invalidateExport();
      const outcome = await viewer.runQuery(sql);
      if (outcome.status === "error") throw new Error(outcome.message);
    },
    [viewer, invalidateExport, refreshSource, sourceInfo],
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

  function renderViewer(controls: ReactNode = null, feedback: ReactNode = null, viewName: string | null = null) {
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
            {controls}
            <div className="viewer__display-controls">
              <label className="viewer__select-control viewer__select-control--export">
                <select
                  aria-label="Export Query Result"
                  value=""
                  disabled={selectingWorkbook || !queryResult || exportFlow.exporting || state.operation !== null}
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
                  disabled={!queryResult || viewBusy || !state.initialViewResolved}
                  onChange={(event) => {
                    const next = event.target.value as ResultView;
                    viewer.setResultView(next);
                    if (next === "json") setJsonOpened(true);
                  }}
                >
                  <option value="table">Table</option>
                  <option value="json">JSON</option>
                </select>
              </label>
              <label className="viewer__select-control">
                <span className="viewer__control-label">Theme</span>
                <select value={mode} onChange={(event) => setThemeDraft(event.target.value as ThemeMode)}>
                  <option value="light">Light</option>
                  <option value="dark">Dark</option>
                </select>
              </label>
            </div>
          </div>
        </header>
        {feedback}
        {state.viewNotice && (
          <p className="viewer__error" role="alert">
            {state.viewNotice}
          </p>
        )}
        {stored.savePreferences.error && (
          <p className="viewer__error" role="alert">
            Could not save theme: {stored.savePreferences.error.message}
          </p>
        )}
        {state.operation === "restore" && <p role="status">Opening saved view…</p>}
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
        {selectingWorkbook && workbookApi && (
          <div className="viewer__workbook-slot" inert={viewBusy}>
            <WorkbookPicker
              api={workbookApi}
              onSelect={() => {
                setSelectionRevision((current) => current + 1);
                setJsonOpened(false);
              }}
              onCancel={
                dataset
                  ? () => {
                      restoreDatasetFocus.current = true;
                      viewer.setDatasetChooser(false);
                    }
                  : undefined
              }
            />
          </div>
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
              <button ref={changeDatasetButton} disabled={viewBusy} onClick={() => viewer.setDatasetChooser(true)}>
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
              viewName={viewName}
              sqlDraft={sqlDraft}
              defaultSql={DEFAULT_SQL}
              onSqlDraftChange={viewer.setSqlDraft}
              focusOnMount={isWorkbook}
              onRun={runQuery}
              fetchSchema={fetchSchema}
              disabled={
                selectingWorkbook ||
                !state.initialViewResolved ||
                (state.operation !== null && state.operation !== "run")
              }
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
            <div className="viewer__result-pane" hidden={selectingWorkbook || resultView !== "table"} inert={viewBusy}>
              <QueryGrid
                key={`${queryResult.resultId}:${state.gridGeneration}`}
                resultId={queryResult.resultId}
                firstBlock={queryResult.firstBlock}
                theme={viewerTheme}
                fetchRows={api.fetchRows}
                fetchValues={api.fetchValues}
                onResultViewStateChange={observeGridState}
                initialGridState={gridState}
                firstBlockState={state.firstBlockState}
                columnLayout={state.columns}
                onColumnLayoutChange={observeColumnLayout}
              />
            </div>
            {(jsonOpened || resultView === "json") && (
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

  return api.state ? (
    <SavedViews
      viewer={viewer}
      stored={stored}
      disabled={state.operation !== null || !state.fileId || !state.initialViewResolved}
      canSave={!selectingWorkbook}
    >
      {renderViewer}
    </SavedViews>
  ) : (
    renderViewer()
  );
}
