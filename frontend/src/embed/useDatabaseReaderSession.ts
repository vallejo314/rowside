import { useCallback, useEffect, useMemo, useRef, useState } from "react";
import type { QueryRunResponse, ResultViewState } from "../api/contracts";
import { ApiRequestError, ExpiredResultError } from "../api/responses";
import { createDatabaseApi, fetchDatabaseResources, type DatabaseResource } from "../api/databaseApi";
import {
  createDatabaseStateApi,
  fetchDatabaseLaunch,
  type DatabaseLaunch,
  type DatabaseSavedView,
  type DatabaseSavedViewDefinition,
} from "../api/databaseStateApi";
import { databaseEngine } from "../database/engines";
import { usePreparedExport } from "../export/usePreparedExport";
import type { ColumnLayout } from "../viewer/contracts";
import { EMPTY_GRID, type ResourceSession, useDatabaseReaderSessions } from "./useDatabaseReaderSessions";

type OpeningView = { resourceId: string; name: string };
type PendingView = { name: string; first: boolean };

const PREVIOUS_RESULT_NOTICE = "The previous query result is still shown. Export downloads that result.";

function useDatabaseReaderSession(token: string) {
  const [resources, setResources] = useState<DatabaseResource[] | null>(null);
  const [resourcesError, setResourcesError] = useState<string | null>(null);
  const [resourcesAttempt, setResourcesAttempt] = useState(0);
  const [selectedId, setSelectedId] = useState("");
  const { sessions, session, updateSession } = useDatabaseReaderSessions(selectedId);
  const [running, setRunning] = useState(false);
  const [checkingResult, setCheckingResult] = useState<string | null>(null);
  const [viewBusy, setViewBusy] = useState(false);
  const [openingView, setOpeningView] = useState<OpeningView | null>(null);
  const [launch, setLaunch] = useState<DatabaseLaunch | null>(null);
  const [launchError, setLaunchError] = useState<string | null>(null);
  const [launchViewSettled, setLaunchViewSettled] = useState(false);
  const controlsBusy = running || viewBusy || checkingResult !== null;
  const runRequest = useRef<AbortController | null>(null);
  const initialOpened = useRef(false);
  const shareAttempts = useRef(new Map<string, string>());
  const selectedResource = resources?.find((resource) => resource.id === selectedId);
  const selectedEngine = selectedResource ? databaseEngine(selectedResource.kind) : null;
  const resultId = session.result?.result_id;
  const api = useMemo(() => createDatabaseApi(token, selectedId), [token, selectedId]);
  const stateApi = useMemo(() => createDatabaseStateApi(token, selectedId), [token, selectedId]);
  const exportFlow = usePreparedExport(api, session.result?.result_id, session.grid);
  const invalidateExport = exportFlow.invalidate;
  const pendingView = _pendingView(openingView, launch, selectedId, launchViewSettled, session);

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

  const refreshCatalog = () =>
    updateSession(selectedId, (current) => ({ ...current, catalog: null, catalogError: null }));
  const chooseCatalogQuery = (schema: string, relation: string) => {
    if (!selectedEngine || pendingView) return;
    updateSession(selectedId, (current) => ({ ...current, draft: selectedEngine.tableQuery(schema, relation) }));
  };
  const clearActiveView = () =>
    updateSession(selectedId, (current) => ({ ...current, activeView: null, viewName: "", notice: null }));
  const setViewName = (viewName: string) => updateSession(selectedId, (current) => ({ ...current, viewName }));
  const setResultView = (resultView: "table" | "json") =>
    updateSession(selectedId, (current) => ({ ...current, resultView }));
  const retryViews = () => updateSession(selectedId, (current) => ({ ...current, viewsError: null }));
  const setDraft = (draft: string) => updateSession(selectedId, (current) => ({ ...current, draft }));

  const selectResource = (nextId: string) => {
    invalidateExport();
    const prior = sessions[nextId]?.result;
    setCheckingResult(prior ? `${nextId}:${prior.result_id}` : null);
    setSelectedId(nextId);
  };

  return {
    resources,
    resourcesError,
    retryResources: () => setResourcesAttempt((value) => value + 1),
    selectedId,
    selectedResource,
    selectedEngine,
    session,
    refreshCatalog,
    chooseCatalogQuery,
    clearActiveView,
    setViewName,
    setResultView,
    retryViews,
    setDraft,
    selectResource,
    running,
    checkingResult,
    controlsBusy,
    launch,
    launchError,
    pendingView,
    exportFlow,
    api,
    observeGrid,
    observeColumns,
    runQuery,
    openSaved,
    saveView,
    shareView,
    copyView,
    deleteView,
  };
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

export { useDatabaseReaderSession };
