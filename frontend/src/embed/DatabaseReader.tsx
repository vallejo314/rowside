import { type ReactNode, useCallback, useEffect, useMemo, useRef, useState } from "react";
import {
  Button,
  Drawer,
  Loader,
  LoadingOverlay,
  MantineProvider,
  NativeSelect,
  Skeleton,
  TextInput,
  createTheme,
} from "@mantine/core";
import { useMediaQuery } from "@mantine/hooks";
import { type QueryRunResponse, type ResultViewState, EXPORT_FORMATS, type ExportFormat } from "../api/contracts";
import { ApiRequestError, ExpiredResultError } from "../api/responses";
import {
  createDatabaseApi,
  fetchDatabaseResources,
  type DatabaseCatalog,
  type DatabaseResource,
} from "../api/databaseApi";
import {
  createDatabaseStateApi,
  fetchDatabaseLaunch,
  type DatabaseLaunch,
  type DatabaseSavedView,
  type DatabaseSavedViewDefinition,
} from "../api/databaseStateApi";
import { databaseEngine } from "../database/engines";
import { usePreparedExport } from "../export/usePreparedExport";
import { ExportStatus } from "../export/ExportStatus";
import { QueryGrid } from "../grid/QueryGrid";
import { viewerTheme } from "../grid/gridSetup";
import { JsonResultView } from "../json/JsonResultView";
import { ResultArea } from "../ResultArea";
import { SqlEditor } from "../sql/SqlEditor";
import { sqlConfigForDatabaseCatalog } from "../sql/sqlCompletion";
import type { ColumnLayout } from "../viewer/contracts";
import { DatabaseCatalogPane, type DatabaseExplorerState } from "./DatabaseCatalogPane";
import classes from "./DatabaseReader.module.css";

type ResourceSession = {
  draft: string;
  catalog: DatabaseCatalog | null;
  catalogError: string | null;
  result: (QueryRunResponse & { sql: string }) | null;
  grid: ResultViewState;
  firstBlockState: ResultViewState;
  columns: ColumnLayout[];
  resultView: "table" | "json";
  views: DatabaseSavedView[] | null;
  viewsError: string | null;
  activeView: DatabaseSavedView | null;
  viewName: string;
  notice: string | null;
};
type OpeningView = { resourceId: string; name: string };
type PendingView = { name: string; first: boolean };

const EMPTY_GRID: ResultViewState = { sorts: [], filters: {} };
const NARROW_QUERY = "(max-width: 64rem)";
const PREVIOUS_RESULT_NOTICE = "The previous query result is still shown. Export downloads that result.";
const EMPTY_SESSION: ResourceSession = {
  draft: "",
  catalog: null,
  catalogError: null,
  result: null,
  grid: EMPTY_GRID,
  firstBlockState: EMPTY_GRID,
  columns: [],
  resultView: "table",
  views: null,
  viewsError: null,
  activeView: null,
  viewName: "",
  notice: null,
};
const theme = createTheme({ primaryColor: "teal", fontFamily: "var(--viewer-font-family)" });

/** Keep each granted database resource's draft and result when switching. */
export function DatabaseReader({ token }: { token: string }) {
  const [resources, setResources] = useState<DatabaseResource[] | null>(null);
  const [resourcesError, setResourcesError] = useState<string | null>(null);
  const [resourcesAttempt, setResourcesAttempt] = useState(0);
  const [selectedId, setSelectedId] = useState("");
  const [sessions, setSessions] = useState<Record<string, ResourceSession>>({});
  const [mode, setMode] = useState<"dark" | "light">("dark");
  const [running, setRunning] = useState(false);
  const [checkingResult, setCheckingResult] = useState<string | null>(null);
  const [viewBusy, setViewBusy] = useState(false);
  const [openingView, setOpeningView] = useState<OpeningView | null>(null);
  const [launch, setLaunch] = useState<DatabaseLaunch | null>(null);
  const [launchError, setLaunchError] = useState<string | null>(null);
  const [launchViewSettled, setLaunchViewSettled] = useState(false);
  const [desktopPaneOpen, setDesktopPaneOpen] = useState(true);
  const [drawerOpen, setDrawerOpen] = useState(false);
  const explorerSnapshot = useRef<{ resourceId: string; state: DatabaseExplorerState } | null>(null);
  const isNarrow = useMediaQuery(NARROW_QUERY, window.matchMedia(NARROW_QUERY).matches, {
    getInitialValueInEffect: false,
  });
  const controlsBusy = running || viewBusy || checkingResult !== null;
  const runRequest = useRef<AbortController | null>(null);
  const initialOpened = useRef(false);
  const shareAttempts = useRef(new Map<string, string>());
  const session = sessions[selectedId] ?? EMPTY_SESSION;
  const selectedResource = resources?.find((resource) => resource.id === selectedId);
  const selectedEngine = selectedResource ? databaseEngine(selectedResource.kind) : null;
  const resultId = session.result?.result_id;
  const api = useMemo(() => createDatabaseApi(token, selectedId), [token, selectedId]);
  const stateApi = useMemo(() => createDatabaseStateApi(token, selectedId), [token, selectedId]);
  const sqlConfig = useMemo(
    () =>
      selectedEngine
        ? sqlConfigForDatabaseCatalog(session.catalog ?? { database_name: "", columns: [] }, selectedEngine)
        : undefined,
    [session.catalog, selectedEngine],
  );
  const exportFlow = usePreparedExport(api, session.result?.result_id, session.grid);
  const invalidateExport = exportFlow.invalidate;
  const pendingView = _pendingView(openingView, launch, selectedId, launchViewSettled, session);
  const showResultStatus = running || checkingResult !== null || Boolean(exportFlow.error || exportFlow.prepared);
  const resultPaneClass = `viewer__result-pane ${showResultStatus ? "" : classes.resultGap}`;

  const updateSession = useCallback((id: string, update: (current: ResourceSession) => ResourceSession) => {
    setSessions((current) => {
      const previous = current[id] ?? EMPTY_SESSION;
      const next = update(previous);
      return next === previous ? current : { ...current, [id]: next };
    });
  }, []);

  useEffect(() => {
    if (!isNarrow) setDrawerOpen(false);
  }, [isNarrow]);

  useEffect(() => {
    const controller = new AbortController();
    void fetchDatabaseLaunch(token, controller.signal)
      .then((next) => {
        if (controller.signal.aborted) return;
        setLaunch(next);
        if (next.resource_id) setSelectedId(next.resource_id);
      })
      .catch((cause: unknown) => {
        if (!controller.signal.aborted)
          setLaunchError(cause instanceof Error ? cause.message : "Could not open the saved view.");
      });
    return () => controller.abort();
  }, [token]);
  const observeGrid = useCallback(
    (grid: ResultViewState) => {
      updateSession(selectedId, (current) => {
        if (!resultId || current.result?.result_id !== resultId) return current;
        return JSON.stringify(current.grid) === JSON.stringify(grid) ? current : { ...current, grid };
      });
    },
    [selectedId, resultId, updateSession],
  );
  const observeColumns = useCallback(
    (columns: ColumnLayout[]) => {
      updateSession(selectedId, (current) => {
        if (!resultId || current.result?.result_id !== resultId) return current;
        return JSON.stringify(current.columns) === JSON.stringify(columns) ? current : { ...current, columns };
      });
    },
    [selectedId, resultId, updateSession],
  );

  useEffect(() => {
    const controller = new AbortController();
    void fetchDatabaseResources(token, controller.signal)
      .then((items) => {
        if (controller.signal.aborted) return;
        setResources(items);
        setResourcesError(null);
        setSelectedId((current) => (items.some((item) => item.id === current) ? current : ""));
      })
      .catch((cause: unknown) => {
        if (!controller.signal.aborted)
          setResourcesError(cause instanceof Error ? cause.message : "Could not load data sources.");
      });
    return () => controller.abort();
  }, [token, resourcesAttempt]);

  useEffect(() => {
    if (!selectedId || session.catalog || session.catalogError) return;
    const controller = new AbortController();
    void api
      .fetchCatalog(controller.signal)
      .then((catalog) => {
        if (!controller.signal.aborted)
          updateSession(selectedId, (current) => ({ ...current, catalog, catalogError: null }));
      })
      .catch((cause: unknown) => {
        if (!controller.signal.aborted)
          updateSession(selectedId, (current) => ({
            ...current,
            catalogError: cause instanceof Error ? cause.message : "Could not read this database schema.",
          }));
      });
    return () => controller.abort();
  }, [api, selectedId, session.catalog, session.catalogError, updateSession]);

  useEffect(() => {
    if (!selectedId || session.views || session.viewsError) return;
    const controller = new AbortController();
    void stateApi
      .load(controller.signal)
      .then((stored) => {
        if (!controller.signal.aborted)
          updateSession(selectedId, (current) => ({ ...current, views: stored.views, viewsError: null }));
      })
      .catch((cause: unknown) => {
        if (!controller.signal.aborted)
          updateSession(selectedId, (current) => ({
            ...current,
            viewsError: cause instanceof Error ? cause.message : "Could not load saved views.",
          }));
      });
    return () => controller.abort();
  }, [selectedId, session.views, session.viewsError, stateApi, updateSession]);

  useEffect(() => {
    const result = session.result;
    const key = result ? `${selectedId}:${result.result_id}` : null;
    if (!result || !key || checkingResult !== key) return;
    const controller = new AbortController();
    void api
      .fetchRows({ result_id: result.result_id, start_row: 0, end_row: 1, ...session.grid }, controller.signal)
      .then(() => {
        if (!controller.signal.aborted) setCheckingResult((current) => (current === key ? null : current));
      })
      .catch((cause: unknown) => {
        if (controller.signal.aborted) return;
        const message = _message(cause);
        updateSession(selectedId, (current) => ({
          ...current,
          result:
            cause instanceof ExpiredResultError ||
            (cause instanceof ApiRequestError && [401, 403, 404].includes(cause.status))
              ? null
              : current.result,
          notice: message,
        }));
        setCheckingResult((current) => (current === key ? null : current));
      });
    return () => controller.abort();
  }, [api, selectedId, session.result, session.grid, checkingResult, updateSession]);

  useEffect(() => () => runRequest.current?.abort(), []);
  useEffect(() => invalidateExport(), [selectedId, session.result?.result_id, session.grid, invalidateExport]);

  const runQuery = useCallback(
    async (sql: string) => {
      if (!selectedId || running || checkingResult) return;
      const controller = new AbortController();
      runRequest.current = controller;
      setRunning(true);
      invalidateExport();
      try {
        const result = await api.fetchRun(sql, controller.signal);
        if (!controller.signal.aborted)
          updateSession(selectedId, (current) => ({
            ...current,
            result: { ...result, sql },
            grid: EMPTY_GRID,
            firstBlockState: EMPTY_GRID,
            columns: [],
            resultView: "table",
            activeView: null,
            notice: null,
          }));
      } catch (cause) {
        if (!controller.signal.aborted)
          updateSession(selectedId, (current) => ({
            ...current,
            notice: current.result ? PREVIOUS_RESULT_NOTICE : null,
          }));
        throw cause;
      } finally {
        if (runRequest.current === controller) {
          runRequest.current = null;
          setRunning(false);
        }
      }
    },
    [api, selectedId, running, checkingResult, updateSession, invalidateExport],
  );

  const refreshViews = useCallback(async () => {
    const stored = await stateApi.load();
    updateSession(selectedId, (current) => ({ ...current, views: stored.views, viewsError: null }));
  }, [selectedId, stateApi, updateSession]);

  const openSaved = useCallback(
    async (selected: DatabaseSavedView, fresh = false) => {
      if (viewBusy || running || checkingResult || !selectedId) return;
      setViewBusy(true);
      setOpeningView({ resourceId: selectedId, name: selected.name });
      invalidateExport();
      try {
        const target = fresh || selected.kind === "private" ? selected : (await stateApi.getShared(selected.id)).view;
        if (!target) throw new Error("This shared view was deleted.");
        const definition = target.definition;
        if (
          definition.source.kind !== "database" ||
          definition.source.resource_id !== selectedId ||
          !selectedEngine?.acceptsSavedView(definition)
        )
          throw new Error("This view belongs to another database resource.");
        const controller = new AbortController();
        runRequest.current = controller;
        const result = await api.fetchRun(definition.sql, controller.signal, definition.grid);
        if (!controller.signal.aborted)
          updateSession(selectedId, (current) => ({
            ...current,
            draft: definition.sql,
            result: { ...result, sql: definition.sql },
            grid: definition.grid,
            firstBlockState: definition.grid,
            columns: _reconcileColumns(definition.columns, result.block.columns),
            resultView: definition.result_view,
            activeView: target,
            viewName: target.name,
            notice: null,
          }));
      } catch (cause) {
        const message = cause instanceof Error ? cause.message : "Could not open the saved view.";
        updateSession(selectedId, (current) => ({
          ...current,
          notice: current.result ? `${message} ${PREVIOUS_RESULT_NOTICE}` : message,
        }));
      } finally {
        runRequest.current = null;
        setOpeningView(null);
        setViewBusy(false);
      }
    },
    [api, selectedId, selectedEngine, stateApi, updateSession, viewBusy, running, checkingResult, invalidateExport],
  );

  useEffect(() => {
    if (
      initialOpened.current ||
      !launch?.initial_view ||
      !selectedResource ||
      launch.resource_id !== selectedId ||
      running ||
      viewBusy
    )
      return;
    initialOpened.current = true;
    if (launch.initial_view.view)
      void openSaved(launch.initial_view.view, true).finally(() => setLaunchViewSettled(true));
    else {
      updateSession(selectedId, (current) => ({ ...current, notice: "This shared view was deleted." }));
      setLaunchViewSettled(true);
    }
  }, [launch, selectedId, selectedResource, openSaved, updateSession, running, viewBusy]);

  const saveView = useCallback(async () => {
    if (!selectedEngine || !session.result || !session.viewName.trim() || controlsBusy) return;
    setViewBusy(true);
    const definition: DatabaseSavedViewDefinition = {
      version: 3,
      source: { kind: "database", resource_id: selectedId, engine: selectedEngine.kind },
      sql: session.result.sql,
      grid: session.grid,
      columns: session.columns,
      result_view: session.resultView,
    };
    try {
      const saved =
        session.activeView?.kind === "shared"
          ? await stateApi.updateShared(session.viewName.trim(), definition, session.activeView)
          : await stateApi.save(session.viewName.trim(), definition, session.activeView ?? undefined);
      updateSession(selectedId, (current) => ({
        ...current,
        activeView: saved,
        viewName: saved.name,
        notice: saved.reply_warning ?? null,
      }));
      await refreshViews();
    } catch (cause) {
      updateSession(selectedId, (current) => ({ ...current, notice: _message(cause) }));
    } finally {
      setViewBusy(false);
    }
  }, [selectedId, selectedEngine, session, controlsBusy, stateApi, updateSession, refreshViews]);

  const shareView = useCallback(async () => {
    const active = session.activeView;
    if (!active || active.kind !== "private" || !launch?.launch.thread || viewBusy) return;
    const name = session.viewName.trim();
    if (!name) return;
    const signature = `${active.id}:${active.revision}:${name}`;
    const operationId = shareAttempts.current.get(signature) ?? _operationId();
    shareAttempts.current.set(signature, operationId);
    setViewBusy(true);
    try {
      const shared = await stateApi.share(name, active, operationId);
      shareAttempts.current.delete(signature);
      updateSession(selectedId, (current) => ({ ...current, activeView: shared, viewName: shared.name, notice: null }));
      await refreshViews();
    } catch (cause) {
      updateSession(selectedId, (current) => ({ ...current, notice: _message(cause) }));
    } finally {
      setViewBusy(false);
    }
  }, [session.activeView, session.viewName, launch, viewBusy, stateApi, selectedId, updateSession, refreshViews]);

  const copyView = useCallback(async () => {
    const active = session.activeView;
    if (!active || active.kind !== "shared" || viewBusy) return;
    setViewBusy(true);
    try {
      const copied = await stateApi.copy(active);
      updateSession(selectedId, (current) => ({ ...current, activeView: copied, viewName: copied.name, notice: null }));
      await refreshViews();
    } catch (cause) {
      updateSession(selectedId, (current) => ({ ...current, notice: _message(cause) }));
    } finally {
      setViewBusy(false);
    }
  }, [session.activeView, viewBusy, stateApi, selectedId, updateSession, refreshViews]);

  const deleteView = useCallback(async () => {
    const active = session.activeView;
    if (!active || viewBusy) return;
    setViewBusy(true);
    try {
      await stateApi.delete(active);
      updateSession(selectedId, (current) => ({ ...current, activeView: null, viewName: "", notice: null }));
      await refreshViews();
    } catch (cause) {
      updateSession(selectedId, (current) => ({ ...current, notice: _message(cause) }));
    } finally {
      setViewBusy(false);
    }
  }, [session.activeView, viewBusy, stateApi, selectedId, updateSession, refreshViews]);

  const catalogPane = selectedEngine && (
    <DatabaseCatalogPane
      key={`catalog:${selectedId}`}
      sourceLabel={selectedResource?.label ?? "Database Source"}
      engine={selectedEngine}
      catalog={session.catalog}
      error={session.catalogError}
      collapsed={!isNarrow && !desktopPaneOpen}
      queryDisabled={pendingView !== null}
      initialState={explorerSnapshot.current?.resourceId === selectedId ? explorerSnapshot.current.state : null}
      onStateChange={(state) => {
        explorerSnapshot.current = { resourceId: selectedId, state };
      }}
      onToggle={isNarrow ? undefined : () => setDesktopPaneOpen((open) => !open)}
      onRefresh={() => updateSession(selectedId, (current) => ({ ...current, catalog: null, catalogError: null }))}
      onUseQuery={(schema, relation) => {
        if (pendingView) return;
        updateSession(selectedId, (current) => ({
          ...current,
          draft: selectedEngine.tableQuery(schema, relation),
        }));
        if (isNarrow) setDrawerOpen(false);
      }}
    />
  );
  const savedControls = selectedResource && (
    <section className={classes.saved} aria-label="Saved Views">
      <label className={classes.control}>
        <span>Saved Views</span>
        <NativeSelect
          aria-label="Saved Views"
          value={session.activeView ? `${session.activeView.kind}:${session.activeView.id}` : ""}
          disabled={controlsBusy || !session.views}
          onChange={(event) => {
            const value = event.currentTarget.value;
            const selected = session.views?.find((item) => `${item.kind}:${item.id}` === value);
            if (selected) void openSaved(selected);
            else
              updateSession(selectedId, (current) => ({
                ...current,
                activeView: null,
                viewName: "",
                notice: null,
              }));
          }}
        >
          <option value="">New View</option>
          {(["private", "shared"] as const).map((kind) => (
            <optgroup key={kind} label={kind === "private" ? "Private Views" : "Shared Views"}>
              {session.views
                ?.filter((view) => view.kind === kind)
                .map((view) => (
                  <option key={view.id} value={`${view.kind}:${view.id}`}>
                    {view.name}
                  </option>
                ))}
            </optgroup>
          ))}
        </NativeSelect>
      </label>
      <label className={classes.control}>
        <span>View Name</span>
        <TextInput
          aria-label="View Name"
          value={session.viewName}
          maxLength={100}
          disabled={controlsBusy}
          onChange={(event) => {
            const viewName = event.currentTarget.value;
            updateSession(selectedId, (current) => ({ ...current, viewName }));
          }}
        />
      </label>
      <Button
        variant="light"
        disabled={!session.result || !session.viewName.trim() || controlsBusy}
        onClick={() => void saveView()}
      >
        {session.activeView ? "Update View" : "Save View"}
      </Button>
      {session.activeView?.kind === "private" && (
        <Button variant="light" disabled={!launch?.launch.thread || controlsBusy} onClick={() => void shareView()}>
          Share View
        </Button>
      )}
      {session.activeView?.kind === "shared" && (
        <Button variant="light" disabled={controlsBusy} onClick={() => void copyView()}>
          Copy to Private
        </Button>
      )}
      {session.activeView && (
        <Button variant="light" color="red" disabled={controlsBusy} onClick={() => void deleteView()}>
          Delete View
        </Button>
      )}
    </section>
  );
  const resultControls = selectedResource && session.result && (
    <section className={classes.resultControls} aria-label="Result Controls">
      <label className={classes.control}>
        <span>View</span>
        <NativeSelect
          aria-label="Result View"
          value={session.resultView}
          disabled={controlsBusy}
          onChange={(event) => {
            const resultView = event.currentTarget.value as "table" | "json";
            updateSession(selectedId, (current) => ({ ...current, resultView }));
          }}
        >
          <option value="table">Table</option>
          <option value="json">JSON</option>
        </NativeSelect>
      </label>
      <label className={classes.control}>
        <span>Export</span>
        <NativeSelect
          aria-label="Export Query Result"
          value=""
          disabled={exportFlow.exporting || controlsBusy}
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
        </NativeSelect>
      </label>
    </section>
  );

  return (
    <MantineProvider theme={theme} forceColorScheme={mode}>
      <main className={`viewer viewer--${mode} ag-theme-mode ${classes.page}`} data-ag-theme-mode={mode}>
        <header className={`viewer__header ${classes.header}`}>
          <h1 className={classes.screenReaderTitle}>{selectedEngine?.readerTitle ?? "Database Reader"}</h1>
          {savedControls}
          {resultControls}
          <div className={classes.controls}>
            <label className={classes.control}>
              <span>Source</span>
              <NativeSelect
                aria-label="Database Source"
                value={selectedId}
                disabled={controlsBusy || !resources}
                onChange={(event) => {
                  invalidateExport();
                  explorerSnapshot.current = null;
                  const nextId = event.currentTarget.value;
                  const prior = sessions[nextId]?.result;
                  setCheckingResult(prior ? `${nextId}:${prior.result_id}` : null);
                  setSelectedId(nextId);
                }}
              >
                <option value="">Choose Source</option>
                {resources?.map((resource) => (
                  <option key={resource.id} value={resource.id}>
                    {resource.label}
                  </option>
                ))}
              </NativeSelect>
            </label>
            <label className={classes.control}>
              <span>Theme</span>
              <NativeSelect
                aria-label="Theme"
                value={mode}
                onChange={(event) => setMode(event.currentTarget.value as "dark" | "light")}
              >
                <option value="dark">Dark</option>
                <option value="light">Light</option>
              </NativeSelect>
            </label>
          </div>
        </header>
        {!resources && !resourcesError && <p role="status">Loading sources…</p>}
        {resourcesError && (
          <p className="viewer__error" role="alert">
            {resourcesError}{" "}
            <Button variant="subtle" onClick={() => setResourcesAttempt((value) => value + 1)}>
              Retry Sources
            </Button>
          </p>
        )}
        {resources?.length === 0 && <p>No database resources are available for this account.</p>}
        {launchError && (
          <p className="viewer__error" role="alert">
            {launchError}
          </p>
        )}
        {selectedResource && (
          <div
            className={`${classes.workspace} ${isNarrow ? "" : desktopPaneOpen ? classes.workspaceWithPane : classes.workspaceWithCollapsedPane}`}
          >
            {isNarrow ? (
              <Drawer
                opened={drawerOpen}
                onClose={() => setDrawerOpen(false)}
                title="Database Explorer"
                size="min(24rem, 90vw)"
                keepMounted
              >
                <div id="database-schema-pane">{catalogPane}</div>
              </Drawer>
            ) : (
              <aside id="database-schema-pane" className={classes.catalogColumn}>
                {catalogPane}
              </aside>
            )}
            <div className={classes.queryWorkspace}>
              {isNarrow && (
                <Button
                  className={classes.paneToggle}
                  size="xs"
                  variant="subtle"
                  aria-controls="database-schema-pane"
                  aria-expanded={drawerOpen}
                  aria-haspopup="dialog"
                  onClick={() => setDrawerOpen(true)}
                >
                  Browse Database
                </Button>
              )}
              {!session.views && !session.viewsError && <p role="status">Loading saved views…</p>}
              {session.viewsError && (
                <p className="viewer__error" role="alert">
                  {session.viewsError}{" "}
                  <Button
                    size="xs"
                    variant="subtle"
                    onClick={() => updateSession(selectedId, (current) => ({ ...current, viewsError: null }))}
                  >
                    Retry Saved Views
                  </Button>
                </p>
              )}
              {session.notice && (
                <p className="viewer__error" role="alert">
                  {session.notice}
                </p>
              )}
              <_SavedViewStage pending={pendingView}>
                <SqlEditor
                  key={selectedId}
                  mode={mode}
                  sqlDraft={session.draft}
                  defaultSql=""
                  sqlConfig={sqlConfig}
                  onSqlDraftChange={(draft) => updateSession(selectedId, (current) => ({ ...current, draft }))}
                  onRun={runQuery}
                  disabled={controlsBusy}
                />
                {showResultStatus && (
                  <ResultArea
                    feedback={
                      running ? (
                        <p role="status">Running query…</p>
                      ) : checkingResult ? (
                        <p role="status">Checking saved result…</p>
                      ) : null
                    }
                  >
                    {(exportFlow.error || exportFlow.prepared) && (
                      <>
                        {exportFlow.error && (
                          <p className="viewer__error" role="alert">
                            {exportFlow.error}
                          </p>
                        )}
                        {exportFlow.prepared && (
                          <ExportStatus
                            prepared={exportFlow.prepared}
                            copied={exportFlow.copied}
                            linkInputRef={exportFlow.linkInputRef}
                            onCopy={() => void exportFlow.copyLink()}
                          />
                        )}
                      </>
                    )}
                  </ResultArea>
                )}
                {session.result && !checkingResult && (
                  <>
                    <div className={resultPaneClass} hidden={session.resultView !== "table"}>
                      <QueryGrid
                        key={session.result.result_id}
                        resultId={session.result.result_id}
                        firstBlock={session.result.block}
                        theme={viewerTheme}
                        fetchRows={api.fetchRows}
                        fetchValues={api.fetchValues}
                        initialGridState={session.grid}
                        firstBlockState={session.firstBlockState}
                        columnLayout={session.columns}
                        onColumnLayoutChange={observeColumns}
                        onResultViewStateChange={observeGrid}
                      />
                    </div>
                    {session.resultView === "json" && (
                      <div className={resultPaneClass}>
                        <JsonResultView
                          key={`${session.result.result_id}:${JSON.stringify(session.grid)}`}
                          resultId={session.result.result_id}
                          gridState={session.grid}
                          visible
                          fetchJson={api.fetchJson}
                        />
                      </div>
                    )}
                  </>
                )}
              </_SavedViewStage>
            </div>
          </div>
        )}
      </main>
    </MantineProvider>
  );
}

function _pendingView(
  opening: OpeningView | null,
  launch: DatabaseLaunch | null,
  resourceId: string,
  launchViewSettled: boolean,
  session: ResourceSession,
): PendingView | null {
  const name =
    opening?.resourceId === resourceId
      ? opening.name
      : launch?.initial_view && launch.resource_id === resourceId && !launchViewSettled
        ? (launch.initial_view.view?.name ?? "Saved View")
        : null;
  return name === null ? null : { name, first: !session.draft && !session.result };
}

function _SavedViewStage({ pending, children }: { pending: PendingView | null; children: ReactNode }) {
  if (pending?.first)
    return (
      <div className={classes.initialView} aria-busy="true">
        <_OpeningMessage name={pending.name} />
        <Skeleton className={classes.mutedSkeleton} height="8rem" radius="sm" />
        <Skeleton className={`${classes.mutedSkeleton} ${classes.resultSkeleton}`} radius="sm" />
      </div>
    );
  return (
    <div className={classes.queryStage} aria-busy={pending ? "true" : undefined}>
      <div className={classes.queryStageContent} inert={Boolean(pending)}>
        {children}
      </div>
      {pending && (
        <LoadingOverlay
          visible
          overlayProps={{ backgroundOpacity: 0.5 }}
          loaderProps={{
            children: <_OpeningMessage name={pending.name} />,
          }}
        />
      )}
    </div>
  );
}

function _OpeningMessage({ name }: { name: string }) {
  return (
    <div className={classes.openingMessage} role="status">
      <Loader size="sm" /> <span>Opening {name}…</span>
    </div>
  );
}

function _message(cause: unknown): string {
  return cause instanceof Error ? cause.message : "Could not update the saved view.";
}

function _operationId(): string {
  return Array.from(crypto.getRandomValues(new Uint8Array(16)), (byte) => byte.toString(16).padStart(2, "0")).join("");
}

function _reconcileColumns(layout: ColumnLayout[], columns: QueryRunResponse["block"]["columns"]): ColumnLayout[] {
  const types = new Map(columns.map((column) => [column.name, column.data_type]));
  const retained = layout.filter((column) => types.get(column.column) === column.data_type);
  const known = new Set(retained.map((column) => column.column));
  return [
    ...retained,
    ...columns
      .filter((column) => !known.has(column.name))
      .map((column) => ({
        column: column.name,
        data_type: column.data_type,
        width: 120,
        flex: 1,
        hidden: false,
        pinned: null,
      })),
  ];
}
