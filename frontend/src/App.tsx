/**
 * Top-level file viewer coordinating SQL editing, Table/JSON results,
 * workbook selection, saved views, exports, and reading-position recovery.
 */

import { useCallback, useEffect, useLayoutEffect, useMemo, useRef, useState, useSyncExternalStore } from "react";
import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { Button, Drawer, MantineProvider } from "@mantine/core";
import { useMediaQuery } from "@mantine/hooks";
import { viewerTheme } from "./grid/gridSetup";
import { SqlEditor } from "./sql/SqlEditor";
import { ExportStatus } from "./export/ExportStatus";
import { JsonResultView } from "./json/JsonResultView";
import { QueryGrid } from "./grid/QueryGrid";
import { ResultArea } from "./ResultArea";
import { formatFileSize } from "./formatFileSize";
import { usePreparedExport } from "./export/usePreparedExport";
import { demoApi } from "./api/demoApi";
import { EXPORT_FORMATS, MAX_QUERY_ROWS, type ExportFormat, type ViewerApi, type ViewerSourceInfo } from "./api/types";
import { WorkbookPicker } from "./workbook/WorkbookPicker";
import type { WorkbookDataset } from "./workbook/types";
import { rangeAddress } from "./workbook/ranges";
import { DEFAULT_SQL, ViewerController } from "./viewer/ViewerController";
import { useStoredViewer } from "./viewer/useStoredViewer";
import { SavedViews, type SavedViewRenderContext } from "./viewer/SavedViews";
import type { ColumnLayout, JsonPosition, ResultView, ViewerRecovery } from "./viewer/types";
import { FileViewerRecovery, type WorkbookRecoveryStatus } from "./viewer/FileViewerRecovery";
import { ControlSelect } from "./viewer/ControlSelect";
import { useViewerPosition } from "./viewer/useViewerPosition";
import { mantineTheme } from "./theme";
import { COMPACT_QUERY } from "./viewer/compactReader";

type ThemeMode = "light" | "dark";
type ViewerSessionProps = { api: ViewerApi; embedded: boolean; recovery?: ViewerRecovery };

/**
 * Render the file viewer for `api` (defaulting to `demoApi`).
 *
 * Remounts the React Query client and `ViewerController` whenever
 * `api.state?.sessionKey` changes. Set `embedded` for compact Slack iframe
 * chrome and pass `recovery` to enable local draft, selection, and scroll
 * bookmark persistence.
 */
function App({
  api = demoApi,
  embedded = false,
  recovery,
}: {
  api?: ViewerApi;
  embedded?: boolean;
  recovery?: ViewerRecovery;
}) {
  return <ViewerSession key={api.state?.sessionKey} api={api} embedded={embedded} recovery={recovery} />;
}

function ViewerSession({ api, embedded, recovery }: ViewerSessionProps) {
  const [client] = useState(() => new QueryClient());
  useEffect(() => () => client.clear(), [client]);
  return (
    <QueryClientProvider client={client}>
      <ViewerApp key={api.state?.sessionKey} api={api} embedded={embedded} recovery={recovery} />
    </QueryClientProvider>
  );
}

function ViewerApp({ api, embedded, recovery }: ViewerSessionProps) {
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
  if (resultView === "json" && !jsonOpened) setJsonOpened(true);
  const compact = useMediaQuery(COMPACT_QUERY, window.matchMedia(COMPACT_QUERY).matches, {
    getInitialValueInEffect: false,
  });
  const [controlsOpen, setControlsOpen] = useState(false);
  const compactEmbedded = compact && embedded;
  const [pendingFocus, setPendingFocus] = useState<"controls" | "query" | null>(null);
  const [sourceInfo, setSourceInfo] = useState<ViewerSourceInfo | null>(null);
  const [sourceError, setSourceError] = useState<string | null>(null);
  const [selectionRevision, setSelectionRevision] = useState(0);
  const [workbookRecovery, setWorkbookRecovery] = useState<WorkbookRecoveryStatus | null>(null);
  const sourceRequest = useRef<AbortController | null>(null);
  const controlsButton = useRef<HTMLButtonElement>(null);
  const changeDatasetButton = useRef<HTMLButtonElement>(null);
  const resultPane = useRef<HTMLDivElement>(null);
  const restoreDatasetFocus = useRef(false);
  const readerInputAt = useRef(0);
  const exportFlow = usePreparedExport(api, queryResult?.resultId, gridState);
  const invalidateExport = exportFlow.invalidate;
  const fileId = stored.data?.scope.file_id;
  const savePreferences = stored.savePreferences.mutate;
  const persistedTheme = stored.data?.preferences.theme;
  const initialViewStarted = useRef(false);

  useEffect(() => {
    const media = window.matchMedia(COMPACT_QUERY);
    const closeOnWide = (event: MediaQueryListEvent) => {
      if (!event.matches) setControlsOpen(false);
    };
    media.addEventListener("change", closeOnWide);
    return () => media.removeEventListener("change", closeOnWide);
  }, []);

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
  const recoverFile = Boolean(recovery && api.state && !isWorkbook);
  const recoverWorkbook = Boolean(recovery && api.workbook && isWorkbook && stored.data && !stored.data.initial_view);
  const restoringWorkbook = recoverWorkbook && state.initialViewResolved && workbookRecovery === null;
  const workbookOwnsStartup = restoringWorkbook || (recoverWorkbook && workbookRecovery === "recovered");
  const recoverPosition = recoverFile || recoverWorkbook;
  const selectingWorkbook = isWorkbook && state.initialViewResolved && !restoringWorkbook && (choosing || !dataset);
  const recordReaderInput =
    recoverPosition && queryResult && !selectingWorkbook
      ? () => {
          readerInputAt.current = Date.now();
        }
      : undefined;
  const position = useViewerPosition({
    viewer,
    generation: state.gridGeneration,
    resultId: queryResult?.resultId,
    enabled: recoverPosition && !selectingWorkbook,
  });
  const restoreReaderPage = position.restorePage;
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
  const observeJsonPosition = useCallback(
    (position: JsonPosition) =>
      viewer.observeJsonPosition(position, state.jsonGeneration, queryResult!.resultId, gridState),
    [viewer, state.jsonGeneration, queryResult, gridState],
  );
  const fetchSchema = useCallback(
    (signal?: AbortSignal) => api.fetchSchema({ datasetId: dataset?.dataset_id }, signal),
    [api, dataset?.dataset_id],
  );
  const finishWorkbookSelection = useCallback((selectedDataset: WorkbookDataset) => {
    const needsQuery = selectedDataset.row_count > MAX_QUERY_ROWS;
    setPendingFocus(window.matchMedia(COMPACT_QUERY).matches ? (needsQuery ? "query" : "controls") : null);
    setSelectionRevision((current) => current + 1);
    setJsonOpened(false);
    setWorkbookRecovery("ready");
  }, []);
  const workbookApi = useMemo(
    () =>
      api.workbook && {
        ...api.workbook,
        select: async (selection: Parameters<typeof viewer.importDataset>[0], signal?: AbortSignal) => {
          const outcome = await viewer.importDataset(selection, signal);
          if (outcome.status !== "success")
            throw new Error(outcome.status === "error" ? outcome.message : "Selection was cancelled.");
          // Success already committed the dataset. Closing the picker can then abort its signal.
          const selectedDataset = viewer.getSnapshot().dataset!;
          finishWorkbookSelection(selectedDataset);
          return selectedDataset;
        },
      },
    [api.workbook, viewer, finishWorkbookSelection],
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
      recoverFile ||
      workbookOwnsStartup ||
      !state.initialViewResolved ||
      viewer.getSnapshot().startupError ||
      (isWorkbook && (!dataset || dataset.row_count > MAX_QUERY_ROWS)) ||
      viewer.getSnapshot().queryResult ||
      (viewer.getSnapshot().operation !== null && viewer.getSnapshot().operation !== "run")
    )
      return;
    const controller = new AbortController();
    void viewer.loadInitialQuery({}, controller.signal);
    return () => controller.abort();
  }, [viewer, sourceInfo, isWorkbook, dataset, state.initialViewResolved, recoverFile, workbookOwnsStartup]);

  useEffect(() => () => viewer.disconnect(), [viewer]);

  useLayoutEffect(() => {
    if (selectingWorkbook || !restoreDatasetFocus.current) return;
    restoreDatasetFocus.current = false;
    const trigger = changeDatasetButton.current;
    const main = position.mainRef.current;
    if (!recoverWorkbook || !main || !trigger || !viewer.getSnapshot().position) {
      trigger?.focus();
      return;
    }
    restoreReaderPage();
    const button = trigger.getBoundingClientRect();
    const viewport = main.getBoundingClientRect();
    const target =
      button.top >= viewport.top && button.bottom <= viewport.bottom ? trigger : (resultPane.current ?? trigger);
    target.focus({ preventScroll: true });
  }, [selectingWorkbook, recoverWorkbook, position.mainRef, restoreReaderPage, viewer]);

  useEffect(() => {
    if (selectingWorkbook || !pendingFocus) return;
    const frame = requestAnimationFrame(() => {
      if (pendingFocus === "query") document.getElementById("query-heading")?.focus();
      else controlsButton.current?.focus();
      setPendingFocus(null);
    });
    return () => cancelAnimationFrame(frame);
  }, [selectingWorkbook, pendingFocus]);

  /** Replace the active result only after Run succeeds. */
  const runQuery = useCallback(
    async (sql: string) => {
      if (recoverPosition) readerInputAt.current = Date.now();
      if (!sourceInfo) {
        setSourceError(null);
        refreshSource();
      }
      invalidateExport();
      const outcome = await viewer.runQuery(sql);
      if (outcome.status === "error") throw new Error(outcome.message);
    },
    [viewer, invalidateExport, refreshSource, sourceInfo, recoverPosition],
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

  const displayControls = (
    <div className="viewer__display-controls">
      <div className="viewer__select-control viewer__select-control--export">
        <ControlSelect
          aria-label="Export Query Result"
          value={null}
          placeholder={exportFlow.exporting ? "Exporting…" : "Export Query Result"}
          data={EXPORT_FORMATS}
          disabled={selectingWorkbook || !queryResult || exportFlow.exporting || state.operation !== null}
          onChange={(value) => {
            if (value) void exportFlow.prepare(value as ExportFormat);
          }}
        />
      </div>
      <div className="viewer__select-control">
        <ControlSelect
          label="View"
          aria-label="View"
          data={[
            { value: "table", label: "Table" },
            { value: "json", label: "JSON" },
          ]}
          value={resultView}
          disabled={!queryResult || viewBusy || !state.initialViewResolved}
          onChange={(value) => {
            if (value) viewer.setResultView(value as ResultView);
          }}
        />
      </div>
      <div className="viewer__select-control">
        <ControlSelect
          label="Theme"
          aria-label="Theme"
          value={mode}
          data={[
            { value: "light", label: "Light" },
            { value: "dark", label: "Dark" },
          ]}
          onChange={(value) => {
            if (value) setThemeDraft(value as ThemeMode);
          }}
        />
      </div>
    </div>
  );

  function renderViewer(
    { controls, feedback, viewName }: SavedViewRenderContext = {
      controls: null,
      feedback: null,
      viewName: null,
    },
  ) {
    const controlsVisible = compact && controlsOpen;
    const queryAvailable = Boolean(sourceInfo && (!isWorkbook || dataset));
    const queryVisible = queryAvailable && !selectingWorkbook;
    const sourceDetails = (
      <>
        <p className="viewer__eyebrow">{sourceLabel}</p>
        <h1>{sourceInfo?.filename ?? (sourceError ? "File Unavailable" : "Loading File…")}</h1>
        <p className="viewer__description">{sourceDescription}</p>
      </>
    );
    const openControls = (
      <Button
        ref={controlsButton}
        variant="light"
        onClick={() => setControlsOpen(true)}
        aria-expanded={controlsOpen}
        aria-haspopup="dialog"
      >
        Controls
      </Button>
    );
    const viewFeedback = (
      <>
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
      </>
    );
    const exportError = exportFlow.error && (
      <p className="viewer__error" role="alert">
        {exportFlow.error}
      </p>
    );
    const exportStatus = exportFlow.prepared && (
      <ExportStatus
        prepared={exportFlow.prepared}
        copied={exportFlow.copied}
        copying={exportFlow.copying}
        linkInputRef={exportFlow.linkInputRef}
        onCopy={() => void exportFlow.copyLink()}
      />
    );
    return (
      <main
        ref={position.mainRef}
        onScroll={position.onPageScroll}
        onClickCapture={recordReaderInput}
        onKeyDownCapture={recordReaderInput}
        onPointerDownCapture={recordReaderInput}
        onTouchMoveCapture={recordReaderInput}
        onWheelCapture={recordReaderInput}
        className={`viewer viewer--${mode}${compact ? " viewer--compact" : ""}${selectingWorkbook ? " viewer--choosing" : ""} ag-theme-mode`}
        data-ag-theme-mode={mode}
        aria-label={compactEmbedded ? (sourceInfo?.filename ?? "File Viewer") : undefined}
      >
        {(recoverFile || recoverWorkbook) && recovery && stored.data && sourceInfo && (
          <FileViewerRecovery
            viewer={viewer}
            recovery={recovery}
            identity={stored.data}
            ready={state.initialViewResolved}
            onWorkbookRecoveryComplete={recoverWorkbook ? setWorkbookRecovery : undefined}
            readerInputAt={readerInputAt}
          />
        )}
        {(!compactEmbedded || !queryVisible) && (
          <header className="viewer__header">
            {!compactEmbedded && <div className="viewer__heading">{sourceDetails}</div>}
            <div className="viewer__controls">{compact ? openControls : displayControls}</div>
          </header>
        )}
        {compact ? (
          <Drawer
            opened={controlsOpen}
            onClose={() => setControlsOpen(false)}
            title="Controls"
            closeButtonProps={{ "aria-label": "Close Controls", className: "viewer__touch-close" }}
            position="right"
            size="min(26rem, 92vw)"
          >
            <div className="viewer__mobile-controls">
              {compactEmbedded && <div className="viewer__heading">{sourceDetails}</div>}
              {controls}
              {displayControls}
              {controlsVisible && viewFeedback}
              {controlsVisible && exportError}
              {controlsVisible && exportStatus}
            </div>
          </Drawer>
        ) : (
          controls
        )}
        {!controlsVisible && viewFeedback}
        {sourceError && (
          <p className="viewer__error" role="alert">
            {sourceError}{" "}
            <Button
              variant="subtle"
              onClick={() => {
                setSourceError(null);
                refreshSource();
              }}
            >
              Retry Source
            </Button>
          </p>
        )}
        {restoringWorkbook && <p role="status">Reopening workbook selection…</p>}
        {selectingWorkbook && workbookApi && (
          <div className="viewer__workbook-slot" inert={viewBusy && state.operation !== "select"}>
            {workbookRecovery === "failed" && (
              <p className="viewer__error" role="alert">
                Could not reopen the previous workbook selection. Choose a dataset to continue.
              </p>
            )}
            <WorkbookPicker
              api={workbookApi}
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
              <Button
                ref={changeDatasetButton}
                variant="light"
                disabled={viewBusy}
                onClick={() => viewer.setDatasetChooser(true)}
              >
                Change Dataset
              </Button>
            </div>
            {dataset.warnings.map((warning) => (
              <p className="workbook-notice" key={warning}>
                {warning}
              </p>
            ))}
            {dataset.row_count > MAX_QUERY_ROWS && !queryResult && (
              <p role="status">
                Selection imported. Add WHERE, an aggregation, or LIMIT to return at most 100,000 rows, then run the
                query.
              </p>
            )}
          </>
        )}
        {queryAvailable && (
          <div className="viewer__sql-slot" hidden={selectingWorkbook}>
            <SqlEditor
              key={`${dataset?.dataset_id ?? "file"}:${selectionRevision}`}
              mode={mode}
              viewName={viewName}
              sqlDraft={sqlDraft}
              defaultSql={DEFAULT_SQL}
              onSqlDraftChange={viewer.setSqlDraft}
              focusOnMount={isWorkbook && !compact}
              onRun={runQuery}
              fetchSchema={fetchSchema}
              disabled={selectingWorkbook || !state.initialViewResolved || viewBusy}
              actions={compactEmbedded && queryVisible ? openControls : undefined}
            />
          </div>
        )}
        <ResultArea
          feedback={
            !selectingWorkbook && (startupLoading || startupError || (!controlsVisible && exportError)) ? (
              <>
                {startupLoading && <p role="status">Loading data…</p>}
                {startupError && (
                  <p className="viewer__error" role="alert">
                    {startupError} Run the query to retry.
                  </p>
                )}
                {!controlsVisible && exportError}
              </>
            ) : null
          }
        >
          {!controlsVisible && exportStatus}
        </ResultArea>
        {queryResult && (
          <>
            <div
              ref={resultView === "table" ? resultPane : undefined}
              tabIndex={recoverWorkbook ? -1 : undefined}
              className="viewer__result-pane"
              hidden={selectingWorkbook || resultView !== "table"}
              inert={viewBusy}
            >
              <QueryGrid
                key={state.gridGeneration}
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
                initialPosition={recoverPosition ? state.position : null}
                onPositionChange={recoverPosition ? position.onGridPositionChange : undefined}
                onViewportReady={recoverPosition ? position.restorePage : undefined}
              />
            </div>
            {(jsonOpened || resultView === "json") && (
              <div
                ref={resultView === "json" ? resultPane : undefined}
                tabIndex={recoverWorkbook ? -1 : undefined}
                className="viewer__result-pane"
                hidden={selectingWorkbook || resultView !== "json"}
                inert={viewBusy}
              >
                <JsonResultView
                  resultId={queryResult.resultId}
                  gridState={gridState}
                  visible={!selectingWorkbook && resultView === "json"}
                  fetchJson={api.fetchJson}
                  initialPosition={recoverPosition ? state.jsonPosition : null}
                  restoreKey={state.jsonGeneration}
                  onPositionChange={recoverPosition ? observeJsonPosition : undefined}
                  onViewportReady={recoverPosition ? position.restorePage : undefined}
                />
              </div>
            )}
          </>
        )}
      </main>
    );
  }

  const content = api.state ? (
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
  return (
    <MantineProvider theme={mantineTheme} forceColorScheme={mode}>
      {content}
    </MantineProvider>
  );
}

export { App };
