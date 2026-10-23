import { useCallback, useEffect, useMemo, useRef, useState } from "react";
import { Button, MantineProvider, NativeSelect, TextInput, createTheme } from "@mantine/core";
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
import { usePreparedExport } from "../export/usePreparedExport";
import { ExportStatus } from "../export/ExportStatus";
import { QueryGrid } from "../grid/QueryGrid";
import { viewerTheme } from "../grid/gridSetup";
import { JsonResultView } from "../json/JsonResultView";
import { ResultArea } from "../ResultArea";
import { SqlEditor } from "../sql/SqlEditor";
import { sqlConfigForDatabaseCatalog } from "../sql/sqlCompletion";
import type { ColumnLayout } from "../viewer/contracts";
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

const EMPTY_GRID: ResultViewState = { sorts: [], filters: {} };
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

/** Open a granted PostgreSQL resource and keep its draft and result when switching. */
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
  const [launch, setLaunch] = useState<DatabaseLaunch | null>(null);
  const [launchError, setLaunchError] = useState<string | null>(null);
  const controlsBusy = running || viewBusy || checkingResult !== null;
  const runRequest = useRef<AbortController | null>(null);
  const initialOpened = useRef(false);
  const shareAttempts = useRef(new Map<string, string>());
  const session = sessions[selectedId] ?? EMPTY_SESSION;
  const resultId = session.result?.result_id;
  const api = useMemo(() => createDatabaseApi(token, selectedId), [token, selectedId]);
  const stateApi = useMemo(() => createDatabaseStateApi(token, selectedId), [token, selectedId]);
  const sqlConfig = useMemo(() => sqlConfigForDatabaseCatalog(session.catalog ?? { columns: [] }), [session.catalog]);
  const exportFlow = usePreparedExport(api, session.result?.result_id, session.grid);
  const invalidateExport = exportFlow.invalidate;
  const selectedResource = resources?.find((resource) => resource.id === selectedId);

  const updateSession = useCallback((id: string, update: (current: ResourceSession) => ResourceSession) => {
    setSessions((current) => {
      const previous = current[id] ?? EMPTY_SESSION;
      const next = update(previous);
      return next === previous ? current : { ...current, [id]: next };
    });
  }, []);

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
      invalidateExport();
      try {
        const target = fresh || selected.kind === "private" ? selected : (await stateApi.getShared(selected.id)).view;
        if (!target) throw new Error("This shared view was deleted.");
        const definition = target.definition;
        if (
          definition.version !== 2 ||
          definition.source.kind !== "database" ||
          definition.source.resource_id !== selectedId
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
        updateSession(selectedId, (current) => ({
          ...current,
          notice: cause instanceof Error ? cause.message : "Could not open the saved view.",
        }));
      } finally {
        runRequest.current = null;
        setViewBusy(false);
      }
    },
    [api, selectedId, stateApi, updateSession, viewBusy, running, checkingResult, invalidateExport],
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
    if (launch.initial_view.view) void openSaved(launch.initial_view.view, true);
    else updateSession(selectedId, (current) => ({ ...current, notice: "This shared view was deleted." }));
  }, [launch, selectedId, selectedResource, openSaved, updateSession, running, viewBusy]);

  const saveView = useCallback(async () => {
    if (!selectedId || !session.result || !session.viewName.trim() || controlsBusy) return;
    setViewBusy(true);
    const definition: DatabaseSavedViewDefinition = {
      version: 2,
      source: { kind: "database", resource_id: selectedId },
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
  }, [selectedId, session, controlsBusy, stateApi, updateSession, refreshViews]);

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

  const catalogRelations = useMemo(() => {
    const relations = new Map<string, { schema: string; table: string; kind: "table" | "view"; columns: string[] }>();
    for (const column of session.catalog?.columns ?? []) {
      const key = `${column.schema_name}\u0000${column.table_name}`;
      const relation = relations.get(key) ?? {
        schema: column.schema_name,
        table: column.table_name,
        kind: column.relation_kind,
        columns: [],
      };
      relation.columns.push(`${column.column_name} · ${column.data_type}`);
      relations.set(key, relation);
    }
    return [...relations.values()];
  }, [session.catalog]);

  return (
    <MantineProvider theme={theme} forceColorScheme={mode}>
      <main className={`viewer viewer--${mode} ag-theme-mode ${classes.page}`} data-ag-theme-mode={mode}>
        <header className="viewer__header">
          <div className="viewer__heading">
            <p className="viewer__eyebrow">POSTGRESQL READER</p>
            <h1>{selectedResource?.label ?? "SQL Reader"}</h1>
            <p className="viewer__description">
              {selectedResource
                ? "Run a read query against this configured source."
                : "Choose an authorized source to begin."}
            </p>
          </div>
          <div className={classes.controls}>
            <label className={classes.control}>
              <span>Source</span>
              <NativeSelect
                aria-label="Database Source"
                value={selectedId}
                disabled={controlsBusy || !resources}
                onChange={(event) => {
                  invalidateExport();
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
          <>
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
                <Button
                  variant="light"
                  disabled={!launch?.launch.thread || controlsBusy}
                  onClick={() => void shareView()}
                >
                  Share View
                </Button>
              )}
              {session.activeView?.kind === "shared" && (
                <Button variant="light" disabled={controlsBusy} onClick={() => void copyView()}>
                  Copy to Private
                </Button>
              )}
              {session.activeView && (
                <Button variant="subtle" color="red" disabled={controlsBusy} onClick={() => void deleteView()}>
                  Delete View
                </Button>
              )}
            </section>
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
            <section className={classes.catalog} aria-label="Database Schema">
              <div className={classes.sectionHeading}>
                <h2>Schema</h2>
                {session.catalogError && (
                  <Button
                    size="xs"
                    variant="light"
                    onClick={() => updateSession(selectedId, (current) => ({ ...current, catalogError: null }))}
                  >
                    Retry Schema
                  </Button>
                )}
              </div>
              {!session.catalog && !session.catalogError && <p role="status">Loading schema…</p>}
              {session.catalogError && (
                <p className="viewer__error" role="alert">
                  {session.catalogError}
                </p>
              )}
              {session.catalog && catalogRelations.length === 0 && <p>No readable tables or views were found.</p>}
              <div className={classes.relations}>
                {catalogRelations.map((relation) => (
                  <details key={`${relation.schema}.${relation.table}`} className={classes.relation}>
                    <summary>
                      {relation.schema}.{relation.table} <span>{relation.kind}</span>
                    </summary>
                    <ul>
                      {relation.columns.map((column) => (
                        <li key={column}>{column}</li>
                      ))}
                    </ul>
                    <Button
                      size="xs"
                      variant="light"
                      onClick={() =>
                        updateSession(selectedId, (current) => ({
                          ...current,
                          draft: `SELECT * FROM ${_quoteIdentifier(relation.schema)}.${_quoteIdentifier(relation.table)} LIMIT 1000`,
                        }))
                      }
                    >
                      Use Query
                    </Button>
                  </details>
                ))}
              </div>
            </section>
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
            <ResultArea
              feedback={
                running ? (
                  <p role="status">Running query…</p>
                ) : checkingResult ? (
                  <p role="status">Checking saved result…</p>
                ) : null
              }
            >
              {session.result && (
                <div className={classes.resultActions}>
                  <span>Result from the last successful Run</span>
                  <label className={classes.control}>
                    <span>View</span>
                    <NativeSelect
                      aria-label="Result View"
                      value={session.resultView}
                      disabled={controlsBusy}
                      onChange={(event) => {
                        const resultView = event.currentTarget.value as "table" | "json";
                        updateSession(selectedId, (current) => ({
                          ...current,
                          resultView,
                        }));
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
                </div>
              )}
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
            </ResultArea>
            {session.result && !checkingResult && (
              <>
                <div className="viewer__result-pane" hidden={session.resultView !== "table"}>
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
                  <div className="viewer__result-pane">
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
          </>
        )}
      </main>
    </MantineProvider>
  );
}

function _quoteIdentifier(identifier: string): string {
  return `"${identifier.replaceAll('"', '""')}"`;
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
