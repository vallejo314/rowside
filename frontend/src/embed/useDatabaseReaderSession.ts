import { useCallback, useEffect, useMemo, useRef, useState } from "react";
import _ from "lodash";
import type { ResultViewState } from "../api/types";
import { ApiRequestError, ExpiredResultError } from "../api/responses";
import { createDatabaseApi, fetchDatabaseResources } from "../api/databaseApi";
import type {
  DatabaseResource,
  DatabaseQueryTarget,
  DatabaseReaderSession,
  DatabaseLaunch,
  DatabaseSavedView,
  DatabaseSavedViewDefinition,
} from "../database/types";
import { createDatabaseStateApi, fetchDatabaseLaunch } from "../api/databaseStateApi";
import { databaseEngine } from "../database/engines";
import { usePreparedExport } from "../export/usePreparedExport";
import type { ColumnLayout } from "../viewer/types";
import { reconcileColumnLayout } from "../viewer/columnLayout";
import { EMPTY_GRID, useDatabaseReaderSessions } from "./useDatabaseReaderSessions";

type OpeningView = { resourceId: string; name: string };
type PendingView = { name: string; first: boolean };

const PREVIOUS_RESULT_NOTICE = "The previous query result is still shown. Export downloads that result.";

/**
 * Coordinate database requests and retain each resource's session state.
 * The reader component owns theme, drawer visibility, and focus.
 */
function useDatabaseReaderSession(token: string) {
  const [resources, setResources] = useState<DatabaseResource[] | null>(null);
  const [resourcesError, setResourcesError] = useState<string | null>(null);
  const [resourcesAttempt, setResourcesAttempt] = useState(0);
  const [resourcesLoading, setResourcesLoading] = useState(true);
  const [sourceSelection, setSourceSelection] = useState({ id: "", chosen: false });
  const selectedId = sourceSelection.id;
  const { sessions, session, updateSession } = useDatabaseReaderSessions(selectedId);
  const [running, setRunning] = useState(false);
  const [checkingResult, setCheckingResult] = useState<string | null>(null);
  const [viewBusy, setViewBusy] = useState(false);
  const [openingView, setOpeningView] = useState<OpeningView | null>(null);
  const [launch, setLaunch] = useState<DatabaseLaunch | null>(null);
  const [launchError, setLaunchError] = useState<string | null>(null);
  const [launchAttempt, setLaunchAttempt] = useState(0);
  const [launchLoading, setLaunchLoading] = useState(true);
  const [initialViewFailed, setInitialViewFailed] = useState(false);
  const [launchViewSettled, setLaunchViewSettled] = useState(false);
  const launchRefreshBusy =
    !sourceSelection.chosen && Boolean(launch?.initial_view) && (launchLoading || resourcesLoading);
  const controlsBusy = running || viewBusy || checkingResult !== null || launchRefreshBusy;
  const operationRequest = useRef<AbortController | null>(null);
  const viewsRequest = useRef<{ resourceId: string; controller: AbortController } | null>(null);
  const initialOpened = useRef(false);
  const shareAttempts = useRef(new Map<string, string>());
  const selectedResource = resources?.find((resource) => resource.id === selectedId);
  const selectedEngine = selectedResource ? databaseEngine(selectedResource.kind) : null;
  const resultId = session.result?.result_id;
  const api = useMemo(() => createDatabaseApi(token, selectedId), [token, selectedId]);
  const stateApi = useMemo(() => createDatabaseStateApi(token, selectedId), [token, selectedId]);
  const exportFlow = usePreparedExport(api, session.result?.result_id, session.grid);
  const invalidateExport = exportFlow.invalidate;
  const pendingView = _pendingView(
    openingView,
    launch,
    selectedId,
    sourceSelection.chosen ||
      launchViewSettled ||
      Boolean((!launchLoading && launchError) || (!resourcesLoading && resourcesError)),
    session,
  );
  const launchResourceUnavailable =
    !sourceSelection.chosen &&
    !resourcesLoading &&
    !resourcesError &&
    resources !== null &&
    launch?.resource_id &&
    !resources.some((resource) => resource.id === launch.resource_id);

  useEffect(() => {
    const controller = new AbortController();
    void fetchDatabaseLaunch(token, controller.signal)
      .then((next) => {
        if (controller.signal.aborted) return;
        setLaunch(next);
        setLaunchError(null);
        initialOpened.current = false;
        setInitialViewFailed(false);
        setLaunchViewSettled(false);
      })
      .catch((cause: unknown) => {
        if (!controller.signal.aborted)
          setLaunchError(cause instanceof Error ? cause.message : "Could not open the saved view.");
      })
      .finally(() => {
        if (!controller.signal.aborted) setLaunchLoading(false);
      });
    return () => controller.abort();
  }, [token, launchAttempt]);

  useEffect(() => {
    if (
      resourcesLoading ||
      resourcesError ||
      !launch?.resource_id ||
      !resources?.some((resource) => resource.id === launch.resource_id)
    )
      return;
    const id = launch.resource_id;
    setSourceSelection((current) => (current.chosen || current.id === id ? current : { id, chosen: false }));
  }, [launch, resources, resourcesLoading, resourcesError]);
  const observeGrid = useCallback(
    (grid: ResultViewState) => {
      updateSession(selectedId, (current) => {
        if (!resultId || current.result?.result_id !== resultId) return current;
        return _.isEqual(current.grid, grid) ? current : { ...current, grid };
      });
    },
    [selectedId, resultId, updateSession],
  );
  const observeColumns = useCallback(
    (columns: ColumnLayout[]) => {
      updateSession(selectedId, (current) => {
        if (!resultId || current.result?.result_id !== resultId) return current;
        return _.isEqual(current.columns, columns) ? current : { ...current, columns };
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
        setSourceSelection((current) =>
          !current.id || items.some((item) => item.id === current.id) ? current : { ...current, id: "" },
        );
      })
      .catch((cause: unknown) => {
        if (!controller.signal.aborted)
          setResourcesError(cause instanceof Error ? cause.message : "Could not load data sources.");
      })
      .finally(() => {
        if (!controller.signal.aborted) setResourcesLoading(false);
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
    if (!selectedId || !session.viewsNeedReload || session.viewsError) return;
    const controller = new AbortController();
    viewsRequest.current = { resourceId: selectedId, controller };
    void stateApi
      .load(controller.signal)
      .then((stored) => {
        if (!controller.signal.aborted)
          updateSession(selectedId, (current) => ({
            ...current,
            views: stored.views,
            viewsError: null,
            viewsNeedReload: false,
          }));
      })
      .catch((cause: unknown) => {
        if (!controller.signal.aborted)
          updateSession(selectedId, (current) => ({
            ...current,
            viewsError: cause instanceof Error ? cause.message : "Could not load saved views.",
            viewsNeedReload: false,
          }));
      });
    return () => {
      controller.abort();
      if (viewsRequest.current?.controller === controller) viewsRequest.current = null;
    };
  }, [selectedId, session.viewsNeedReload, session.viewsError, stateApi, updateSession]);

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

  useEffect(
    () => () => {
      operationRequest.current?.abort();
      operationRequest.current = null;
    },
    [],
  );
  useEffect(() => invalidateExport(), [selectedId, session.result?.result_id, session.grid, invalidateExport]);

  const beginView = useCallback(() => {
    if (operationRequest.current) return null;
    const controller = new AbortController();
    operationRequest.current = controller;
    setViewBusy(true);
    return controller;
  }, []);
  const finishView = useCallback((controller: AbortController) => {
    if (operationRequest.current !== controller) return;
    operationRequest.current = null;
    setOpeningView(null);
    setViewBusy(false);
  }, []);

  const claimSource = useCallback(() => {
    setSourceSelection((current) => (current.chosen ? current : { ...current, chosen: true }));
    initialOpened.current = true;
    setLaunchViewSettled(true);
    setInitialViewFailed(false);
  }, []);

  const runQuery = useCallback(
    async (sql: string) => {
      if (!selectedId || operationRequest.current || checkingResult || launchRefreshBusy) return;
      claimSource();
      const controller = new AbortController();
      operationRequest.current = controller;
      setRunning(true);
      invalidateExport();
      try {
        const result = await api.fetchRun({ sql }, controller.signal);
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
        if (operationRequest.current === controller) {
          operationRequest.current = null;
          setRunning(false);
        }
      }
    },
    [api, selectedId, checkingResult, updateSession, invalidateExport, launchRefreshBusy, claimSource],
  );

  const refreshViews = useCallback(
    async (controller: AbortController) => {
      if (controller.signal.aborted) return;
      if (viewsRequest.current?.resourceId === selectedId) viewsRequest.current.controller.abort();
      try {
        const stored = await stateApi.load(controller.signal);
        if (!controller.signal.aborted)
          updateSession(selectedId, (current) => ({
            ...current,
            views: stored.views,
            viewsError: null,
            viewsNeedReload: false,
          }));
      } catch (cause) {
        if (!controller.signal.aborted)
          updateSession(selectedId, (current) => ({ ...current, viewsError: _message(cause), viewsNeedReload: false }));
      }
    },
    [selectedId, stateApi, updateSession],
  );

  const restoreView = useCallback(
    async (target: DatabaseSavedView, controller: AbortController) => {
      const view = structuredClone(target);
      const definition = view.definition;
      if (
        definition.source.kind !== "database" ||
        definition.source.resource_id !== selectedId ||
        !selectedEngine?.acceptsSavedView(definition)
      )
        throw new Error("This view belongs to another database resource.");
      const result = await api.fetchRun({ sql: definition.sql, state: definition.grid }, controller.signal);
      if (!controller.signal.aborted)
        updateSession(selectedId, (current) => ({
          ...current,
          draft: definition.sql,
          result: { ...result, sql: definition.sql },
          grid: definition.grid,
          firstBlockState: definition.grid,
          columns: reconcileColumnLayout(definition.columns, result.block),
          resultView: definition.result_view,
          activeView: view,
          viewName: view.name,
          notice: null,
        }));
    },
    [api, selectedId, selectedEngine, updateSession],
  );

  const openSaved = useCallback(
    async (selected: DatabaseSavedView, fresh = false) => {
      if (viewBusy || running || checkingResult || !selectedId || launchRefreshBusy) return false;
      const controller = beginView();
      if (!controller) return false;
      if (!fresh) claimSource();
      setOpeningView({ resourceId: selectedId, name: selected.name });
      invalidateExport();
      try {
        const target =
          fresh || selected.kind === "private"
            ? selected
            : (await stateApi.getShared(selected.id, controller.signal)).view;
        if (controller.signal.aborted) return false;
        if (!target) throw new Error("This shared view was deleted.");
        await restoreView(target, controller);
        return !controller.signal.aborted;
      } catch (cause) {
        if (controller.signal.aborted) return false;
        const message = cause instanceof Error ? cause.message : "Could not open the saved view.";
        updateSession(selectedId, (current) => ({
          ...current,
          notice: current.result ? `${message} ${PREVIOUS_RESULT_NOTICE}` : message,
        }));
        return false;
      } finally {
        finishView(controller);
      }
    },
    [
      selectedId,
      stateApi,
      updateSession,
      viewBusy,
      running,
      checkingResult,
      invalidateExport,
      beginView,
      finishView,
      restoreView,
      launchRefreshBusy,
      claimSource,
    ],
  );

  useEffect(() => {
    if (
      initialOpened.current ||
      sourceSelection.chosen ||
      launchLoading ||
      resourcesLoading ||
      resourcesError ||
      !launch?.initial_view ||
      !selectedResource ||
      launch.resource_id !== selectedId ||
      running ||
      viewBusy
    )
      return;
    initialOpened.current = true;
    if (launch.initial_view.view)
      void openSaved(launch.initial_view.view, true).then((opened) => {
        setInitialViewFailed(!opened);
        setLaunchViewSettled(true);
      });
    else {
      updateSession(selectedId, (current) => ({ ...current, notice: "This shared view was deleted." }));
      setLaunchViewSettled(true);
    }
  }, [
    launch,
    selectedId,
    selectedResource,
    openSaved,
    updateSession,
    running,
    viewBusy,
    sourceSelection.chosen,
    resourcesLoading,
    resourcesError,
    launchLoading,
  ]);

  const saveView = useCallback(async () => {
    if (!selectedEngine || !session.result || !session.viewName.trim() || controlsBusy) return;
    const controller = beginView();
    if (!controller) return;
    const definition: DatabaseSavedViewDefinition = {
      version: 3,
      source: { kind: "database", resource_id: selectedId, engine: selectedEngine.kind },
      sql: session.result.sql,
      grid: session.grid,
      columns: session.columns,
      result_view: session.resultView,
    };
    const name = session.viewName.trim();
    const active = session.activeView;
    try {
      const saved =
        active?.kind === "shared"
          ? await stateApi.updateShared({ name, definition, view_id: active.id, expected_revision: active.revision })
          : await stateApi.saveView({
              name,
              definition,
              ...(active ? { view_id: active.id, expected_revision: active.revision } : {}),
            });
      if (controller.signal.aborted) return;
      updateSession(selectedId, (current) => _receiveView(current, saved));
      await refreshViews(controller);
    } catch (cause) {
      if (controller.signal.aborted) return;
      updateSession(selectedId, (current) => ({ ...current, notice: _message(cause) }));
      await refreshViews(controller);
    } finally {
      finishView(controller);
    }
  }, [selectedId, selectedEngine, session, controlsBusy, stateApi, updateSession, refreshViews, beginView, finishView]);

  const shareView = useCallback(async () => {
    const active = session.activeView;
    if (!active || active.kind !== "private" || !launch?.launch.thread || viewBusy) return;
    const name = session.viewName.trim();
    if (!name) return;
    const controller = beginView();
    if (!controller) return;
    const signature = `${active.id}:${active.revision}:${name}`;
    const operationId = shareAttempts.current.get(signature) ?? _operationId();
    shareAttempts.current.set(signature, operationId);
    try {
      const shared = await stateApi.shareView({
        name,
        private_view_id: active.id,
        expected_revision: active.revision,
        operation_id: operationId,
      });
      if (controller.signal.aborted) return;
      if (viewsRequest.current?.resourceId === selectedId) viewsRequest.current.controller.abort();
      updateSession(selectedId, (current) => ({ ...current, views: _mergeView(current.views, shared) }));
      if (!_.isEqual(_comparisonDefinition(shared.definition), _comparisonDefinition(active.definition))) {
        setOpeningView({ resourceId: selectedId, name: shared.name });
        invalidateExport();
        await restoreView(shared, controller);
        if (controller.signal.aborted) return;
      }
      shareAttempts.current.delete(signature);
      updateSession(selectedId, (current) => _receiveView(current, shared));
      await refreshViews(controller);
    } catch (cause) {
      if (controller.signal.aborted) return;
      updateSession(selectedId, (current) => ({ ...current, notice: _message(cause) }));
      await refreshViews(controller);
    } finally {
      finishView(controller);
    }
  }, [
    session.activeView,
    session.viewName,
    launch,
    viewBusy,
    stateApi,
    selectedId,
    updateSession,
    refreshViews,
    beginView,
    finishView,
    restoreView,
    invalidateExport,
  ]);

  const copyView = useCallback(async () => {
    const active = session.activeView;
    if (!active || active.kind !== "shared" || viewBusy) return;
    const controller = beginView();
    if (!controller) return;
    try {
      const copied = await stateApi.copyToPrivate({ shared_view_id: active.id, expected_revision: active.revision });
      if (controller.signal.aborted) return;
      updateSession(selectedId, (current) => _receiveView(current, copied));
      await refreshViews(controller);
    } catch (cause) {
      if (controller.signal.aborted) return;
      updateSession(selectedId, (current) => ({ ...current, notice: _message(cause) }));
      await refreshViews(controller);
    } finally {
      finishView(controller);
    }
  }, [session.activeView, viewBusy, stateApi, selectedId, updateSession, refreshViews, beginView, finishView]);

  const deleteView = useCallback(async () => {
    const active = session.activeView;
    if (!active || viewBusy) return;
    const controller = beginView();
    if (!controller) return;
    try {
      const request = { view_id: active.id, expected_revision: active.revision };
      if (active.kind === "shared") await stateApi.deleteShared(request);
      else await stateApi.deleteView(request);
      if (controller.signal.aborted) return;
      updateSession(selectedId, (current) => ({
        ...current,
        activeView: null,
        viewName: "",
        notice: null,
        views: current.views?.filter((view) => view.kind !== active.kind || view.id !== active.id) ?? null,
      }));
      await refreshViews(controller);
    } catch (cause) {
      if (controller.signal.aborted) return;
      updateSession(selectedId, (current) => ({ ...current, notice: _message(cause) }));
      await refreshViews(controller);
    } finally {
      finishView(controller);
    }
  }, [session.activeView, viewBusy, stateApi, selectedId, updateSession, refreshViews, beginView, finishView]);

  const refreshCatalog = () =>
    updateSession(selectedId, (current) => ({ ...current, catalog: null, catalogError: null }));
  const chooseCatalogQuery = ({ schema, relation }: DatabaseQueryTarget) => {
    if (!selectedEngine || pendingView) return;
    claimSource();
    updateSession(selectedId, (current) => ({ ...current, draft: selectedEngine.tableQuery(schema, relation) }));
  };
  const clearActiveView = () =>
    updateSession(selectedId, (current) => ({ ...current, activeView: null, viewName: "", notice: null }));
  const setViewName = (viewName: string) => updateSession(selectedId, (current) => ({ ...current, viewName }));
  const setResultView = (resultView: "table" | "json") =>
    updateSession(selectedId, (current) => ({ ...current, resultView }));
  const retryViews = () => {
    if (operationRequest.current) return;
    updateSession(selectedId, (current) => ({ ...current, viewsNeedReload: true, viewsError: null }));
  };
  const setDraft = (draft: string) => {
    if (pendingView || draft === session.draft) return;
    claimSource();
    updateSession(selectedId, (current) => ({ ...current, draft }));
  };

  const selectResource = (nextId: string) => {
    initialOpened.current = true;
    setLaunchViewSettled(true);
    setInitialViewFailed(false);
    invalidateExport();
    const prior = sessions.get(nextId)?.result;
    setCheckingResult(prior ? `${nextId}:${prior.result_id}` : null);
    setSourceSelection({ id: nextId, chosen: true });
  };

  const retryLaunch = () => {
    if (launchLoading || resourcesLoading || controlsBusy) return;
    setLaunchError(null);
    if (!sourceSelection.chosen && launch?.initial_view) setLaunchViewSettled(false);
    setLaunchLoading(true);
    setResourcesLoading(true);
    setResourcesAttempt((attempt) => attempt + 1);
    setLaunchAttempt((attempt) => attempt + 1);
  };

  return {
    resources,
    resourcesError,
    retryResources: () => {
      setResourcesLoading(true);
      setResourcesAttempt((value) => value + 1);
    },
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
    launchError: launchError ?? (launchResourceUnavailable ? "This shared database source is unavailable." : null),
    launchLoading: launchLoading || resourcesLoading,
    initialViewFailed,
    retryLaunch,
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

function _receiveView(current: DatabaseReaderSession, view: DatabaseSavedView): DatabaseReaderSession {
  return {
    ...current,
    activeView: view,
    viewName: view.name,
    notice: view.reply_warning ?? null,
    views: _mergeView(current.views, view),
  };
}

function _mergeView(views: DatabaseSavedView[] | null, view: DatabaseSavedView): DatabaseSavedView[] {
  return [...(views ?? []).filter((item) => item.kind !== view.kind || item.id !== view.id), view].sort((left, right) =>
    left.name.localeCompare(right.name),
  );
}

function _comparisonDefinition(definition: DatabaseSavedViewDefinition): DatabaseSavedViewDefinition {
  return {
    ...definition,
    version: 3,
    source: { ...definition.source, engine: definition.source.engine ?? "postgres" },
  };
}

function _pendingView(
  opening: OpeningView | null,
  launch: DatabaseLaunch | null,
  resourceId: string,
  launchViewSettled: boolean,
  session: DatabaseReaderSession,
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

export { useDatabaseReaderSession, type PendingView };
