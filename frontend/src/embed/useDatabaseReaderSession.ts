/**
 * State and request hook for `DatabaseReader`.
 *
 * Coordinates resource grants, launch/shared-view bootstrap, per-resource
 * catalogs, SQL runs, Resume Result flows, saved views, exports, local
 * recovery checkpoints, and `401`/`404`/`410` error handling.
 */

import { useCallback, useEffect, useMemo, useRef, useState } from "react";
import _ from "lodash";
import { INITIAL_ROW_BLOCK_SIZE, type QueryRunResponse, type ResultViewState } from "../api/types";
import { ApiRequestError, EXPIRED_RESULT_MESSAGE, ExpiredResultError } from "../api/responses";
import { createDatabaseApi, fetchDatabaseResources } from "../api/databaseApi";
import type {
  DatabaseResource,
  DatabaseQueryTarget,
  DatabaseReaderSession,
  DatabaseLaunch,
  DatabaseReaderSession as ResourceSession,
  DatabaseReadingPosition,
  DatabaseResultDefinition,
  RecoverableDatabaseResult,
  DatabaseScope,
  RecoveryRevision,
  DatabaseSavedView,
  DatabaseSavedViewDefinition,
  PendingDatabaseView,
} from "../database/types";
import { createDatabaseStateApi, fetchDatabaseLaunch } from "../api/databaseStateApi";
import { databaseEngine } from "../database/engines";
import { usePreparedExport } from "../export/usePreparedExport";
import type { ColumnLayout, ViewerRecovery } from "../viewer/types";
import { reconcileColumnLayout } from "../viewer/columnLayout";
import { createShareOperationId } from "../viewer/shareOperation";
import { EMPTY_GRID, EMPTY_POSITION, useDatabaseReaderSessions } from "./useDatabaseReaderSessions";
import {
  createDatabaseRecovery,
  compareResultCheckpoints,
  compareRevisions,
  databaseResourceKey,
  pruneDatabaseRecovery,
  recoveryRevision,
  type Checkpoint,
} from "./databaseRecovery";

type OpeningView = { resourceId: string; name: string };
type SourceSelection = { id: string; chosen: boolean; revision?: RecoveryRevision };

const PREVIOUS_RESULT_NOTICE = "The previous query result is still shown. Export downloads that result.";

/**
 * Manage database reader requests, saved views, recovery checkpoints, and per-resource sessions.
 *
 * Retains separate drafts, catalogs, results, and saved views per `(id, kind)`
 * resource. Evicts sessions when a grant refresh removes access or an endpoint
 * reports `401` or resource-unavailable `404`. Aborts superseded resume
 * requests when Run or saved-view open starts. On HTTP `410` for a live
 * snapshot, clears the expired result while keeping the SQL draft and enables
 * Resume Result when an active local recovery checkpoint is available. Leaves
 * theme, drawer visibility, and focus to `DatabaseReader`.
 */
function useDatabaseReaderSession(token: string, scope?: DatabaseScope, lease?: ViewerRecovery) {
  const [resources, setResources] = useState<DatabaseResource[] | null>(null);
  const [resourcesError, setResourcesError] = useState<string | null>(null);
  const [resourcesAttempt, setResourcesAttempt] = useState(0);
  const [resourcesLoading, setResourcesLoading] = useState(true);
  const [sourceSelection, setSourceSelection] = useState<SourceSelection>({ id: "", chosen: false });
  const [sourceUnavailable, setSourceUnavailable] = useState(false);
  const [sessionExpired, setSessionExpired] = useState(false);
  const available = useRef<DatabaseResource[]>([]);
  const selectedResource = resources?.find((resource) => resource.id === sourceSelection.id);
  const selectedKey = selectedResource ? databaseResourceKey(selectedResource) : "";
  const selectedId = sourceSelection.id;
  const {
    session,
    getSession,
    updateSession: updateStoredSession,
    retainSessions,
  } = useDatabaseReaderSessions(selectedKey);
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
  const [recoveryExpired, setRecoveryExpired] = useState(false);
  const resumes = useRef(new Map<string, AbortController>());
  const [resumingKeys, setResumingKeys] = useState<ReadonlySet<string>>(new Set());
  const recovery = useMemo(
    () =>
      !launchLoading && !launchError && !sessionExpired && launch ? createDatabaseRecovery(scope, launch, lease) : null,
    [scope, lease, launch, launchError, launchLoading, sessionExpired],
  );
  const currentRecovery = useRef(recovery);
  const restoredSource = useRef(false);
  const restoredResources = useRef(new Set<string>());
  const pendingDrafts = useRef(new Map<string, Checkpoint<string>>());
  const launchRefreshBusy =
    !sourceSelection.chosen && Boolean(launch?.initial_view) && (launchLoading || resourcesLoading);
  const controlsBusy = running || viewBusy || checkingResult !== null || launchRefreshBusy;
  const operationRequest = useRef<AbortController | null>(null);
  const viewsRequest = useRef<{ resourceId: string; controller: AbortController } | null>(null);
  const initialOpened = useRef(false);
  const shareAttempts = useRef(new Map<string, string>());
  const selectedEngine = selectedResource ? databaseEngine(selectedResource.kind) : null;
  const resultId = session.result?.result_id;

  const hasResource = useCallback(
    (key: string) => available.current.some((item) => databaseResourceKey(item) === key),
    [],
  );
  const clearResume = useCallback((key: string) => {
    const controller = resumes.current.get(key);
    if (!controller) return;
    resumes.current.delete(key);
    setResumingKeys((keys) => new Set([...keys].filter((entry) => entry !== key)));
    return controller;
  }, []);

  const adoptResources = useCallback(
    (items: DatabaseResource[]) => {
      available.current = items;
      const keys = new Set(items.map(databaseResourceKey));
      retainSessions(keys);
      for (const key of restoredResources.current) if (!keys.has(key)) restoredResources.current.delete(key);
      for (const key of pendingDrafts.current.keys()) if (!keys.has(key)) pendingDrafts.current.delete(key);
      for (const key of resumes.current.keys()) {
        if (!keys.has(key)) clearResume(key)?.abort();
      }
      setResources(items);
    },
    [retainSessions, clearResume],
  );
  const expireSession = useCallback(() => {
    operationRequest.current?.abort();
    viewsRequest.current?.controller.abort();
    adoptResources([]);
    setSourceSelection({ id: "", chosen: true });
    setCheckingResult(null);
    setSessionExpired(true);
  }, [adoptResources]);
  const accessError = useCallback(
    (status: 401 | 404) => {
      if (status === 401) {
        expireSession();
        return;
      }
      if (!hasResource(selectedKey)) return;
      available.current = available.current.filter((item) => databaseResourceKey(item) !== selectedKey);
      setResources(available.current);
      clearResume(selectedKey)?.abort();
      setSourceSelection((current) => (current.id === selectedId ? { id: "", chosen: current.chosen } : current));
      setCheckingResult((current) => (current?.startsWith(`${selectedId}:`) ? null : current));
      setSourceUnavailable(true);
      setResourcesLoading(true);
      setResourcesAttempt((attempt) => attempt + 1);
    },
    [clearResume, expireSession, hasResource, selectedId, selectedKey],
  );
  const updateSession = useCallback(
    (update: (current: ResourceSession) => ResourceSession) => {
      if (hasResource(selectedKey)) updateStoredSession(selectedKey, update);
    },
    [hasResource, selectedKey, updateStoredSession],
  );
  const expireResult = useCallback(
    (resultId: string) => {
      updateSession((current) => {
        if (current.result?.result_id !== resultId) return current;
        const resumable = currentRecovery.current?.isActive() && current.recoverableResult?.definition;
        return { ...current, result: null, notice: resumable ? "This SQL result expired." : EXPIRED_RESULT_MESSAGE };
      });
      setCheckingResult((current) => (current === `${selectedId}:${resultId}` ? null : current));
    },
    [selectedId, updateSession],
  );
  const rememberDraft = useCallback(
    (draft: string, revision = recoveryRevision()) => {
      if (!scope || !lease || !selectedResource || !hasResource(selectedKey)) return;
      const edit = { revision, value: draft };
      if (currentRecovery.current) currentRecovery.current.writeDraft(selectedResource, edit);
      else if (!launch || launchLoading || launchError) pendingDrafts.current.set(selectedKey, edit);
    },
    [scope, lease, selectedResource, selectedKey, hasResource, launch, launchLoading, launchError],
  );
  const api = useMemo(
    () => createDatabaseApi(token, selectedId, accessError, expireResult),
    [token, selectedId, accessError, expireResult],
  );
  const stateApi = useMemo(
    () => createDatabaseStateApi(token, selectedId, accessError),
    [token, selectedId, accessError],
  );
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
        if (controller.signal.aborted) return;
        if (cause instanceof ApiRequestError && cause.status === 401) expireSession();
        else setLaunchError(cause instanceof Error ? cause.message : "Could not open the saved view.");
      })
      .finally(() => {
        if (!controller.signal.aborted) setLaunchLoading(false);
      });
    return () => controller.abort();
  }, [token, launchAttempt, expireSession]);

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
  const updateResultCheckpoint = useCallback(
    (
      current: ResourceSession,
      change: (definition: DatabaseResultDefinition) => DatabaseResultDefinition,
      revision = recoveryRevision(),
    ) => {
      if (recovery && selectedResource && current.recoverableResult && hasResource(selectedKey))
        recovery.updateResult(selectedResource, current.recoverableResult.execution, revision, change);
    },
    [recovery, selectedResource, hasResource, selectedKey],
  );
  const observeGrid = useCallback(
    (grid: ResultViewState, authored = true) => {
      const current = getSession(selectedKey);
      if (!resultId || current.result?.result_id !== resultId || _.isEqual(current.grid, grid)) return;
      updateSession((state) => ({
        ...state,
        grid,
        readingPosition: _resetReadingRows(state.readingPosition),
      }));
      if (authored)
        updateResultCheckpoint(current, (definition) => ({
          ...definition,
          grid,
          ..._resetReadingRows(definition),
        }));
    },
    [getSession, selectedKey, resultId, updateSession, updateResultCheckpoint],
  );
  const observeColumns = useCallback(
    (columns: ColumnLayout[], authored = true) => {
      const current = getSession(selectedKey);
      if (!resultId || current.result?.result_id !== resultId) return;
      const previous = new Map(current.columns.map((column) => [column.column, column]));
      const layout = columns.map((column) => {
        const prior = previous.get(column.column);
        return prior && (column.flex ?? 0) > 0 && (prior.flex ?? 0) > 0 ? { ...column, width: prior.width } : column;
      });
      if (_.isEqual(current.columns, layout)) return;
      updateSession((state) => ({ ...state, columns: layout }));
      if (authored) updateResultCheckpoint(current, (definition) => ({ ...definition, columns: layout }));
    },
    [getSession, selectedKey, resultId, updateSession, updateResultCheckpoint],
  );
  const observeReadingPosition = useCallback(
    (position: Partial<DatabaseReadingPosition>, revision?: RecoveryRevision) => {
      const current = getSession(selectedKey);
      if (
        !resultId ||
        current.result?.result_id !== resultId ||
        current.resultView !== session.resultView ||
        !_.isEqual(current.grid, session.grid)
      )
        return;
      const readingPosition = { ...current.readingPosition, ...position };
      if (_.isEqual(current.readingPosition, readingPosition)) return;
      updateSession((state) => ({ ...state, readingPosition }));
      if (revision)
        updateResultCheckpoint(
          current,
          (definition) => (_.isEqual(definition.grid, current.grid) ? { ...definition, ...position } : definition),
          revision,
        );
    },
    [getSession, resultId, selectedKey, session.grid, session.resultView, updateSession, updateResultCheckpoint],
  );
  const getPagePosition = useCallback(
    () => getSession(selectedKey).readingPosition.pagePosition,
    [getSession, selectedKey],
  );

  const restoreResource = useCallback(
    (resource: DatabaseResource) => {
      if (!recovery?.isActive() || resourcesLoading || resourcesError) return;
      const key = databaseResourceKey(resource);
      if (restoredResources.current.has(key)) return;
      restoredResources.current.add(key);
      const edit = pendingDrafts.current.get(key);
      if (edit) {
        recovery.writeDraft(resource, edit);
        pendingDrafts.current.delete(key);
      } else {
        const saved = recovery.readDraft(resource);
        if (saved) {
          const draft = saved.value ?? "";
          updateStoredSession(key, (current) => (current.draft === draft ? current : { ...current, draft }));
          recovery.writeDraft(resource, saved);
        }
      }
      const live = getSession(key).recoverableResult;
      if (live) recovery.writeResult(resource, { revision: live.execution, value: live });
      else {
        const saved = recovery.readResult(resource);
        if (saved) {
          updateStoredSession(key, (current) => ({ ...current, recoverableResult: saved.value }));
          recovery.writeResult(resource, saved);
        }
      }
    },
    [recovery, resourcesError, resourcesLoading, getSession, updateStoredSession],
  );

  useEffect(() => {
    currentRecovery.current = recovery;
    if (!recovery) return;
    pruneDatabaseRecovery();
    const delay = recovery.millisecondsUntilExpiry();
    if (delay <= 0 || delay > 2_147_483_647) return;
    const timer = setTimeout(() => {
      recovery.expire();
      for (const key of resumes.current.keys()) clearResume(key)?.abort();
      setRecoveryExpired(true);
    }, delay);
    return () => clearTimeout(timer);
  }, [recovery, clearResume]);

  useEffect(() => {
    if (!recovery?.isActive() || resourcesLoading || resourcesError || !resources) return;
    for (const resource of resources) {
      const key = databaseResourceKey(resource);
      if (pendingDrafts.current.has(key) || getSession(key).recoverableResult) restoreResource(resource);
    }
    if (sourceSelection.chosen) {
      restoredSource.current = true;
      if (sourceSelection.revision && (!selectedId || selectedResource))
        recovery.writeSelection({
          revision: sourceSelection.revision,
          value: selectedResource ? { id: selectedResource.id, kind: selectedResource.kind } : null,
        });
      if (selectedResource) restoreResource(selectedResource);
      return;
    }
    if (restoredSource.current) return;
    restoredSource.current = true;
    const saved = recovery.readSelection();
    const identity = saved?.value;
    if (!identity) return;
    const resource = resources.find((item) => databaseResourceKey(item) === databaseResourceKey(identity));
    if (!resource) {
      setSourceUnavailable(true);
      return;
    }
    recovery.writeSelection(saved);
    restoreResource(resource);
    setSourceSelection({ id: resource.id, chosen: false });
  }, [
    recovery,
    getSession,
    resources,
    resourcesError,
    resourcesLoading,
    restoreResource,
    selectedId,
    selectedResource,
    sourceSelection,
  ]);

  useEffect(() => {
    if (sessionExpired) return;
    const controller = new AbortController();
    void fetchDatabaseResources(token, controller.signal)
      .then((items) => {
        if (controller.signal.aborted) return;
        const previous = available.current;
        const lost = previous.filter(
          (resource) => !items.some((item) => databaseResourceKey(item) === databaseResourceKey(resource)),
        );
        adoptResources(items);
        setCheckingResult((current) => (lost.some((item) => current?.startsWith(`${item.id}:`)) ? null : current));
        setResourcesError(null);
        setSourceSelection((current) =>
          lost.some((item) => item.id === current.id) || (current.id && !items.some((item) => item.id === current.id))
            ? { id: "", chosen: current.chosen }
            : current,
        );
      })
      .catch((cause: unknown) => {
        if (controller.signal.aborted) return;
        if (cause instanceof ApiRequestError && cause.status === 401) expireSession();
        else setResourcesError(cause instanceof Error ? cause.message : "Could not load data sources.");
      })
      .finally(() => {
        if (!controller.signal.aborted) setResourcesLoading(false);
      });
    return () => controller.abort();
  }, [token, resourcesAttempt, adoptResources, expireSession, sessionExpired]);

  useEffect(() => {
    if (!selectedKey || session.catalog || session.catalogError) return;
    const controller = new AbortController();
    void api
      .fetchCatalog(controller.signal)
      .then((catalog) => {
        if (!controller.signal.aborted) updateSession((current) => ({ ...current, catalog, catalogError: null }));
      })
      .catch((cause: unknown) => {
        if (!controller.signal.aborted)
          updateSession((current) => ({
            ...current,
            catalogError: cause instanceof Error ? cause.message : "Could not read this database schema.",
          }));
      });
    return () => controller.abort();
  }, [api, selectedId, selectedKey, session.catalog, session.catalogError, updateSession]);

  useEffect(() => {
    if (!selectedKey || !session.viewsNeedReload || session.viewsError) return;
    const controller = new AbortController();
    viewsRequest.current = { resourceId: selectedId, controller };
    void stateApi
      .load(controller.signal)
      .then((stored) => {
        if (!controller.signal.aborted)
          updateSession((current) => ({
            ...current,
            views: stored.views,
            viewsError: null,
            viewsNeedReload: false,
          }));
      })
      .catch((cause: unknown) => {
        if (!controller.signal.aborted)
          updateSession((current) => ({
            ...current,
            viewsError: cause instanceof Error ? cause.message : "Could not load saved views.",
            viewsNeedReload: false,
          }));
      });
    return () => {
      controller.abort();
      if (viewsRequest.current?.controller === controller) viewsRequest.current = null;
    };
  }, [selectedId, selectedKey, session.viewsNeedReload, session.viewsError, stateApi, updateSession]);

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
        if (cause instanceof ExpiredResultError) {
          expireResult(result.result_id);
          return;
        }
        const message = _message(cause);
        updateSession((current) =>
          current.result?.result_id !== result.result_id
            ? current
            : {
                ...current,
                result:
                  cause instanceof ApiRequestError && [401, 403, 404].includes(cause.status) ? null : current.result,
                notice: message,
              },
        );
        setCheckingResult((current) => (current === key ? null : current));
      });
    return () => controller.abort();
  }, [api, selectedId, session.result, session.grid, checkingResult, expireResult, updateSession]);

  useEffect(() => {
    const requests = resumes.current;
    return () => {
      operationRequest.current?.abort();
      operationRequest.current = null;
      for (const controller of requests.values()) controller.abort();
      requests.clear();
    };
  }, []);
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

  const publishQueryResult = useCallback(
    (
      result: QueryRunResponse,
      definition: DatabaseResultDefinition,
      execution: RecoveryRevision,
      view: DatabaseSavedView | null = null,
      resumed = false,
    ) => {
      if (!selectedResource || !hasResource(selectedKey)) return;
      const recoverableResult = { execution, definition };
      updateSession((current) => ({
        ...current,
        ...(view ? { draft: definition.sql } : {}),
        result: { ...result, sql: definition.sql },
        recoverableResult,
        executedHere: true,
        readingPosition: {
          tablePosition: definition.tablePosition,
          jsonPosition: definition.jsonPosition,
          pagePosition: definition.pagePosition,
        },
        grid: definition.grid,
        firstBlockState: definition.grid,
        columns: resumed || view ? reconcileColumnLayout(definition.columns, result.block) : [],
        resultView: definition.mode,
        activeView: view,
        viewName: resumed || view ? (view?.name ?? "") : current.viewName,
        notice: null,
      }));
      if (!resumed) {
        currentRecovery.current?.writeResult(selectedResource, { revision: execution, value: recoverableResult });
        if (view) rememberDraft(definition.sql, execution);
      }
    },
    [selectedResource, selectedKey, hasResource, updateSession, rememberDraft],
  );

  const resumeAvailable = Boolean(
    recovery && !recoveryExpired && !session.result && session.recoverableResult?.definition,
  );
  const resuming = resumingKeys.has(selectedKey);
  const resumeResult = useCallback(async () => {
    if (
      !resumeAvailable ||
      !recovery?.isActive() ||
      !selectedResource ||
      operationRequest.current ||
      checkingResult ||
      resourcesLoading ||
      resourcesError ||
      resumes.current.has(selectedKey)
    )
      return;
    const { saved, fromMemory } = _latestResume(recovery.readResult(selectedResource), getSession(selectedKey));
    const definition = saved?.value.definition;
    if (!definition) {
      updateSession((current) => ({ ...current, recoverableResult: null, executedHere: false }));
      return;
    }
    const controller = new AbortController();
    resumes.current.set(selectedKey, controller);
    setResumingKeys((keys) => new Set(keys).add(selectedKey));
    const isCurrent = () =>
      !controller.signal.aborted && recovery.isActive() && resumes.current.get(selectedKey) === controller;
    updateSession((current) => ({ ...current, notice: null }));
    try {
      let tablePosition = definition.tablePosition;
      const startRow = Math.floor((tablePosition?.row ?? 0) / INITIAL_ROW_BLOCK_SIZE) * INITIAL_ROW_BLOCK_SIZE;
      let result = await api.fetchRun(
        { sql: definition.sql, state: definition.grid, ...(startRow ? { startRow } : {}) },
        controller.signal,
      );
      if (!isCurrent()) return;
      if (tablePosition && result.block.end_of_result) {
        if (startRow && result.block.rows.length === 0) {
          const block = await api.fetchRows(
            {
              result_id: result.result_id,
              start_row: 0,
              end_row: INITIAL_ROW_BLOCK_SIZE,
              ...definition.grid,
            },
            controller.signal,
          );
          tablePosition = { ...tablePosition, row: 0 };
          result = { ...result, block };
        } else {
          const lastRow = Math.max(0, result.block.start_row + result.block.rows.length - 1);
          tablePosition = { ...tablePosition, row: Math.min(tablePosition.row, lastRow) };
        }
      }
      if (!isCurrent()) return;
      const newest = recovery.readResult(selectedResource);
      if ((!newest && !fromMemory) || (newest && compareResultCheckpoints(newest, saved) > 0)) {
        updateSession((current) => ({
          ...current,
          recoverableResult: newest?.value ?? null,
          executedHere: false,
          notice: newest?.value.definition
            ? "A newer saved result is available. Select Resume Result to rerun its query."
            : "The saved result is no longer available. Run your SQL to create a new result.",
        }));
        return;
      }
      if (fromMemory) recovery.writeResult(selectedResource, saved);
      publishQueryResult(result, { ...definition, tablePosition }, saved.value.execution, null, true);
    } catch (error) {
      if (isCurrent()) updateSession((current) => ({ ...current, notice: _message(error) }));
    } finally {
      if (resumes.current.get(selectedKey) === controller) clearResume(selectedKey);
    }
  }, [
    api,
    checkingResult,
    clearResume,
    getSession,
    publishQueryResult,
    recovery,
    resourcesError,
    resourcesLoading,
    resumeAvailable,
    selectedKey,
    selectedResource,
    updateSession,
  ]);

  const runQuery = useCallback(
    async (sql: string) => {
      if (!selectedKey || operationRequest.current || checkingResult || launchRefreshBusy) return;
      claimSource();
      const controller = new AbortController();
      operationRequest.current = controller;
      setRunning(true);
      invalidateExport();
      updateSession((current) => (current.notice === null ? current : { ...current, notice: null }));
      const execution = recoveryRevision();
      clearResume(selectedKey)?.abort();
      try {
        if (controller.signal.aborted) return;
        const result = await api.fetchRun({ sql }, controller.signal);
        if (!controller.signal.aborted) publishQueryResult(result, _resultDefinition(sql), execution);
      } catch (cause) {
        if (!controller.signal.aborted)
          updateSession((current) => ({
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
    [
      api,
      selectedKey,
      checkingResult,
      updateSession,
      invalidateExport,
      launchRefreshBusy,
      claimSource,
      publishQueryResult,
      clearResume,
    ],
  );

  const refreshViews = useCallback(
    async (controller: AbortController) => {
      if (controller.signal.aborted) return;
      if (viewsRequest.current?.resourceId === selectedId) viewsRequest.current.controller.abort();
      try {
        const stored = await stateApi.load(controller.signal);
        if (!controller.signal.aborted)
          updateSession((current) => ({
            ...current,
            views: stored.views,
            viewsError: null,
            viewsNeedReload: false,
          }));
      } catch (cause) {
        if (!controller.signal.aborted)
          updateSession((current) => ({ ...current, viewsError: _message(cause), viewsNeedReload: false }));
      }
    },
    [selectedId, stateApi, updateSession],
  );

  const restoreView = useCallback(
    async (target: DatabaseSavedView, controller: AbortController, execution = recoveryRevision()) => {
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
        publishQueryResult(
          result,
          {
            ..._resultDefinition(definition.sql),
            grid: definition.grid,
            columns: definition.columns,
            mode: definition.result_view,
          },
          execution,
          view,
        );
    },
    [api, selectedId, selectedEngine, publishQueryResult],
  );

  const openSaved = useCallback(
    async (selected: DatabaseSavedView, fresh = false) => {
      if (viewBusy || running || checkingResult || !selectedId || launchRefreshBusy) return false;
      const controller = beginView();
      if (!controller) return false;
      if (!fresh) claimSource();
      setOpeningView({ resourceId: selectedId, name: selected.name });
      invalidateExport();
      const execution = recoveryRevision();
      clearResume(selectedKey)?.abort();
      try {
        if (controller.signal.aborted) return false;
        const target =
          fresh || selected.kind === "private"
            ? selected
            : (await stateApi.getShared(selected.id, controller.signal)).view;
        if (controller.signal.aborted) return false;
        if (!target) throw new Error("This shared view was deleted.");
        await restoreView(target, controller, execution);
        return !controller.signal.aborted;
      } catch (cause) {
        if (controller.signal.aborted) return false;
        const message = cause instanceof Error ? cause.message : "Could not open the saved view.";
        updateSession((current) => ({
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
      selectedKey,
      clearResume,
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
      updateSession((current) => ({ ...current, notice: "This shared view was deleted." }));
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
      updateSession((current) => _receiveView(current, saved));
      await refreshViews(controller);
    } catch (cause) {
      if (controller.signal.aborted) return;
      updateSession((current) => ({ ...current, notice: _message(cause) }));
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
    const operationId = shareAttempts.current.get(signature) ?? createShareOperationId();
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
      updateSession((current) => ({ ...current, views: _mergeView(current.views, shared) }));
      if (!_.isEqual(_comparisonDefinition(shared.definition), _comparisonDefinition(active.definition))) {
        setOpeningView({ resourceId: selectedId, name: shared.name });
        invalidateExport();
        await restoreView(shared, controller);
        if (controller.signal.aborted) return;
      }
      shareAttempts.current.delete(signature);
      updateSession((current) => _receiveView(current, shared));
      await refreshViews(controller);
    } catch (cause) {
      if (controller.signal.aborted) return;
      updateSession((current) => ({ ...current, notice: _message(cause) }));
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
      updateSession((current) => _receiveView(current, copied));
      await refreshViews(controller);
    } catch (cause) {
      if (controller.signal.aborted) return;
      updateSession((current) => ({ ...current, notice: _message(cause) }));
      await refreshViews(controller);
    } finally {
      finishView(controller);
    }
  }, [session.activeView, viewBusy, stateApi, updateSession, refreshViews, beginView, finishView]);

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
      updateSession((current) => ({
        ...current,
        activeView: null,
        viewName: "",
        notice: null,
        views: current.views?.filter((view) => view.kind !== active.kind || view.id !== active.id) ?? null,
      }));
      await refreshViews(controller);
    } catch (cause) {
      if (controller.signal.aborted) return;
      updateSession((current) => ({ ...current, notice: _message(cause) }));
      await refreshViews(controller);
    } finally {
      finishView(controller);
    }
  }, [session.activeView, viewBusy, stateApi, updateSession, refreshViews, beginView, finishView]);

  const refreshCatalog = () => updateSession((current) => ({ ...current, catalog: null, catalogError: null }));
  const chooseCatalogQuery = ({ schema, relation }: DatabaseQueryTarget) => {
    if (!selectedEngine || pendingView) return;
    setDraft(selectedEngine.tableQuery(schema, relation), true);
  };
  const clearActiveView = () =>
    updateSession((current) => ({ ...current, activeView: null, viewName: "", notice: null }));
  const setViewName = (viewName: string) => updateSession((current) => ({ ...current, viewName }));
  const setResultView = (resultView: "table" | "json") => {
    const current = getSession(selectedKey);
    if (current.resultView === resultView) return;
    updateSession((state) => ({ ...state, resultView }));
    if (current.result) updateResultCheckpoint(current, (definition) => ({ ...definition, mode: resultView }));
  };
  const retryViews = () => {
    if (operationRequest.current) return;
    updateSession((current) => ({ ...current, viewsNeedReload: true, viewsError: null }));
  };
  const setDraft = (draft: string, chosenFromExplorer = false) => {
    const unchanged = draft === getSession(selectedKey).draft;
    if (!selectedResource || pendingView || (unchanged && !chosenFromExplorer)) return;
    clearResume(selectedKey)?.abort();
    claimSource();
    if (unchanged) return;
    updateSession((current) => ({ ...current, draft }));
    rememberDraft(draft);
  };

  const selectResource = (nextId: string) => {
    const resource = nextId ? available.current.find((item) => item.id === nextId) : undefined;
    if (nextId && !resource) return;
    clearResume(selectedKey)?.abort();
    claimSource();
    setSourceUnavailable(false);
    invalidateExport();
    if (resource) restoreResource(resource);
    const prior = resource ? getSession(databaseResourceKey(resource)).result : null;
    setCheckingResult(prior ? `${nextId}:${prior.result_id}` : null);
    setSourceSelection({ id: nextId, chosen: true, revision: recoveryRevision() });
  };

  const retryLaunch = () => {
    if (launchLoading || resourcesLoading || controlsBusy) return;
    clearResume(selectedKey)?.abort();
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
    sourceUnavailable,
    sessionExpired,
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
    resuming,
    resumeAvailable,
    resumeResult,
    positionTracking: Boolean(recovery && !recoveryExpired && resultId),
    observeReadingPosition,
    getPagePosition,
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

function _resultDefinition(sql: string): DatabaseResultDefinition {
  return { sql, grid: EMPTY_GRID, columns: [], mode: "table", ...EMPTY_POSITION };
}

function _latestResume(stored: Checkpoint<RecoverableDatabaseResult> | null, current: ResourceSession) {
  const live = current.recoverableResult;
  if (
    !current.executedHere ||
    !live?.definition ||
    (stored && compareRevisions(stored.value.execution, live.execution) >= 0)
  )
    return { saved: stored, fromMemory: false };

  return {
    fromMemory: true,
    saved: {
      revision: live.execution,
      value: {
        execution: live.execution,
        definition: {
          ...live.definition,
          ...current.readingPosition,
          grid: current.grid,
          columns: current.columns,
          mode: current.resultView,
        },
      },
    },
  };
}

function _resetReadingRows(position: DatabaseReadingPosition): DatabaseReadingPosition {
  return {
    tablePosition: position.tablePosition ? { ...position.tablePosition, row: 0 } : null,
    jsonPosition: null,
    pagePosition: position.pagePosition,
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
): PendingDatabaseView | null {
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

export { useDatabaseReaderSession };
