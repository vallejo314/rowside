/** Headless `localStorage` recovery controller for file and workbook viewer sessions. */

import { readLocalStorageValue, useLocalStorage } from "@mantine/hooks";
import _ from "lodash";
import { useEffect, useRef, type RefObject } from "react";
import { DEFAULT_SQL, type ViewerController } from "./ViewerController";
import { MAX_QUERY_ROWS } from "../api/types";
import type { JsonPosition, QueryRecovery, ReaderPosition, ResultSettings, ResultView, ViewerRecovery } from "./types";
import type { WorkbookSelection } from "../workbook/types";
import {
  MAX_SQL_CHARACTERS,
  validateJsonPosition,
  validateReaderPosition,
  validateResultSettings,
  validateSql,
  validateWorkbookSelection,
} from "./validation";
import { DRAFT_STORAGE_PREFIX, draftStorageKeys, type ViewerDraftIdentity } from "./draftKeys";

type FileCheckpoint = {
  sql: string;
  executed_sql: string | null;
  result_settings: ResultSettings | null;
  position: ReaderPosition | null;
  json_position: JsonPosition | null;
  result_view: ResultView | null;
  workbook_selection?: WorkbookSelection;
  expires_at: number;
  updated_at: number;
};
type RecoveryStart = {
  viewer: ViewerController;
  key: string;
  executedSql: string | null;
  settings: ResultSettings | null;
  position: ReaderPosition | null;
  jsonPosition: JsonPosition | null;
  resultView: ResultView;
  updatedAt: number;
};
type FileViewerRecoveryProps = {
  viewer: ViewerController;
  recovery: ViewerRecovery;
  identity: ViewerDraftIdentity;
  ready: boolean;
  onWorkbookRecoveryComplete?: (status: WorkbookRecoveryStatus) => void;
  readerInputAt?: RefObject<number>;
};
type WorkbookRecoveryStatus = "ready" | "recovered" | "failed";

/**
 * Restore and watch a lease-scoped file or workbook checkpoint in `localStorage` once `ready` is true.
 *
 * Prunes expired checkpoints across leases and removes the active checkpoint
 * when the lease expires or a draft exceeds `MAX_SQL_CHARACTERS`. Timestamps
 * passive result and viewport updates from `readerInputAt` so stale callbacks
 * do not overwrite newer edits from another grant. Runs workbook selection
 * recovery instead of direct file recovery when `onWorkbookRecoveryComplete`
 * is provided.
 */
function FileViewerRecovery({
  viewer,
  recovery,
  identity,
  ready,
  onWorkbookRecoveryComplete,
  readerInputAt,
}: FileViewerRecoveryProps) {
  const { prefix, key } = draftStorageKeys(identity, recovery.reference);
  const [, setCheckpoint, removeCheckpoint] = useLocalStorage<FileCheckpoint | null>({
    key,
    defaultValue: null,
    getInitialValueInEffect: false,
    sync: false,
    deserialize: _readCheckpoint,
  });
  // Keep the chosen checkpoint when Strict Mode replays the effect.
  const restored = useRef<RecoveryStart | null>(null);
  const expiresAt = recovery.expires_at;

  useEffect(() => {
    if (!ready) return;
    _pruneCheckpoints();
    const controller = new AbortController();
    if (expiresAt <= Date.now() / 1000) {
      removeCheckpoint();
      if (onWorkbookRecoveryComplete) onWorkbookRecoveryComplete("ready");
      else void viewer.recoverFileQuery({}, controller.signal);
      return () => controller.abort();
    }
    let unsubscribe = () => {};
    const timer = setTimeout(
      () => {
        unsubscribe();
        removeCheckpoint();
      },
      expiresAt * 1000 - Date.now(),
    );
    const cleanup = () => {
      controller.abort();
      clearTimeout(timer);
      unsubscribe();
    };
    const persist = (checkpoint: FileCheckpoint) => {
      if (checkpoint.sql.length > MAX_SQL_CHARACTERS || expiresAt <= Date.now() / 1000) removeCheckpoint();
      else
        setCheckpoint({
          ...checkpoint,
          result_settings: checkpoint.executed_sql ? checkpoint.result_settings : null,
          position: checkpoint.executed_sql ? checkpoint.position : null,
          json_position: checkpoint.executed_sql ? checkpoint.json_position : null,
        });
    };
    if (onWorkbookRecoveryComplete) {
      const saved = _newestCheckpoint(prefix, "workbook");
      const snapshot = viewer.getSnapshot();
      const watchWorkbook = (checkpoint: FileCheckpoint) => {
        if (expiresAt <= Date.now() / 1000) return;
        unsubscribe = _watchCheckpoint(
          viewer,
          { ...checkpoint, expires_at: expiresAt },
          persist,
          "workbook",
          readerInputAt,
        );
      };
      if (saved?.workbook_selection && !snapshot.selection && !snapshot.operation) {
        void viewer.importDataset(saved.workbook_selection, controller.signal).then((outcome) => {
          if (controller.signal.aborted) return;
          if (outcome.status !== "success") {
            watchWorkbook(_captureWorkbook(viewer, expiresAt));
            onWorkbookRecoveryComplete("failed");
            return;
          }
          const dataset = viewer.getSnapshot().dataset!;
          // Old selection-only checkpoints used an empty draft and no result view.
          viewer.setSqlDraft(saved.result_view === null && saved.sql === "" ? DEFAULT_SQL : saved.sql);
          if (saved.result_view) viewer.setResultView(saved.result_view);
          watchWorkbook({ ...saved, sql: viewer.getSnapshot().sqlDraft, result_view: viewer.getSnapshot().resultView });
          const hasCustomQuery = saved.executed_sql !== null && saved.executed_sql !== DEFAULT_SQL;
          if (hasCustomQuery || dataset.row_count <= MAX_QUERY_ROWS) {
            void viewer.loadInitialQuery(_queryRecovery(saved), controller.signal);
          }
          onWorkbookRecoveryComplete("recovered");
        });
      } else {
        watchWorkbook(_captureWorkbook(viewer, expiresAt));
        onWorkbookRecoveryComplete("ready");
      }
      return cleanup;
    }
    let start = restored.current;
    if (!start || start.viewer !== viewer || start.key !== key) {
      const saved = _newestCheckpoint(prefix, "file");
      const outcome = saved ? viewer.restoreSqlDraft(saved.sql) : null;
      const accepted = outcome?.status === "success" ? saved : null;
      const current = viewer.getSnapshot();
      const executedSql = accepted?.executed_sql ?? current.queryResult?.sql ?? null;
      start = {
        viewer,
        key,
        executedSql,
        settings:
          accepted?.result_settings ??
          (current.queryResult?.sql === executedSql ? { grid: current.grid, columns: current.columns } : null),
        position: accepted?.position ?? (current.queryResult?.sql === executedSql ? current.position : null),
        jsonPosition:
          accepted?.json_position ?? (current.queryResult?.sql === executedSql ? current.jsonPosition : null),
        resultView: accepted?.result_view ?? current.resultView,
        updatedAt: accepted ? accepted.updated_at : Date.now(),
      };
      restored.current = start;
    }
    const checkpoint: FileCheckpoint = {
      sql: viewer.getSnapshot().sqlDraft,
      executed_sql: start.executedSql,
      result_settings: start.settings,
      position: start.position,
      json_position: start.jsonPosition,
      result_view: start.resultView,
      expires_at: expiresAt,
      updated_at: start.updatedAt,
    };
    unsubscribe = _watchCheckpoint(viewer, checkpoint, persist, "file", readerInputAt);
    void viewer.recoverFileQuery(_queryRecovery(checkpoint), controller.signal);
    return cleanup;
  }, [
    key,
    prefix,
    expiresAt,
    ready,
    viewer,
    setCheckpoint,
    removeCheckpoint,
    onWorkbookRecoveryComplete,
    readerInputAt,
  ]);

  return null;
}

function _queryRecovery(checkpoint: FileCheckpoint): QueryRecovery {
  return {
    sql: checkpoint.executed_sql ?? undefined,
    settings: checkpoint.result_settings ?? undefined,
    position: checkpoint.position ?? undefined,
    jsonPosition: checkpoint.json_position,
    resultView: checkpoint.result_view ?? undefined,
  };
}

function _captureWorkbook(viewer: ViewerController, expiresAt: number): FileCheckpoint {
  const current = viewer.getSnapshot();
  return {
    sql: current.sqlDraft,
    executed_sql: current.queryResult?.sql ?? null,
    result_settings: { grid: current.grid, columns: current.columns },
    position: current.position,
    json_position: current.jsonPosition,
    result_view: current.resultView,
    workbook_selection: current.selection ?? undefined,
    expires_at: expiresAt,
    updated_at: Date.now(),
  };
}

function _watchCheckpoint(
  viewer: ViewerController,
  initial: FileCheckpoint,
  persist: (checkpoint: FileCheckpoint) => void,
  kind: "file" | "workbook",
  readerInputAt?: RefObject<number>,
) {
  let previous = viewer.getSnapshot();
  let checkpoint = initial;
  if (kind === "file" || checkpoint.workbook_selection) persist(checkpoint);
  return viewer.subscribe(() => {
    const next = viewer.getSnapshot();
    const selectionChanged = kind === "workbook" && next.selection !== previous.selection;
    const edited = selectionChanged || next.sqlDraft !== previous.sqlDraft || next.resultView !== previous.resultView;
    const resultChanged = next.queryResult !== previous.queryResult;
    const settingsChanged = next.grid !== previous.grid || next.columns !== previous.columns;
    const positionChanged = next.position !== previous.position;
    const jsonPositionChanged = next.jsonPosition !== previous.jsonPosition;
    const visibleChanged =
      selectionChanged ||
      resultChanged ||
      settingsChanged ||
      ((positionChanged || jsonPositionChanged) && next.queryResult !== null);
    const updated: FileCheckpoint = {
      ...checkpoint,
      sql: next.sqlDraft,
      executed_sql: visibleChanged ? (next.queryResult?.sql ?? null) : checkpoint.executed_sql,
      result_settings: visibleChanged ? { grid: next.grid, columns: next.columns } : checkpoint.result_settings,
      position: visibleChanged || positionChanged ? next.position : checkpoint.position,
      json_position:
        selectionChanged || resultChanged || jsonPositionChanged || !_.isEqual(next.grid, previous.grid)
          ? next.jsonPosition
          : checkpoint.json_position,
      result_view: next.resultView !== previous.resultView ? next.resultView : checkpoint.result_view,
      ...(selectionChanged ? { workbook_selection: next.selection ?? undefined } : {}),
    };
    previous = next;
    if ((kind === "file" || updated.workbook_selection) && !_.isEqual(updated, checkpoint)) {
      // Query results and viewport measurements can arrive after another grant records a newer edit.
      const updatedAt = edited ? Date.now() : Math.max(readerInputAt?.current ?? 0, checkpoint.updated_at);
      checkpoint = { ...updated, updated_at: updatedAt };
      persist(checkpoint);
    }
  });
}

function _readCheckpoint(raw: string | undefined): FileCheckpoint | null {
  try {
    const parsed: unknown = JSON.parse(raw ?? "null");
    if (!parsed || typeof parsed !== "object" || Array.isArray(parsed)) return null;
    const value = parsed as Record<string, unknown>;
    if (
      typeof value.sql !== "string" ||
      value.sql.length > MAX_SQL_CHARACTERS ||
      typeof value.expires_at !== "number" ||
      !Number.isSafeInteger(value.expires_at) ||
      value.expires_at <= 0
    )
      return null;
    if (
      value.updated_at !== undefined &&
      (typeof value.updated_at !== "number" || !Number.isSafeInteger(value.updated_at) || value.updated_at < 0)
    )
      return null;
    const executedSql = value.executed_sql ?? null;
    if (executedSql !== null && typeof executedSql !== "string") return null;
    if (executedSql !== null) validateSql(executedSql);
    const resultSettings = value.result_settings as ResultSettings | null | undefined;
    if (resultSettings != null) validateResultSettings(resultSettings);
    const position = value.position as ReaderPosition | null | undefined;
    if (position != null) validateReaderPosition(position);
    const jsonPosition = value.json_position as JsonPosition | null | undefined;
    if (jsonPosition != null) validateJsonPosition(jsonPosition);
    const resultView = value.result_view ?? null;
    if (resultView !== null && resultView !== "table" && resultView !== "json") return null;
    const selection = value.workbook_selection as WorkbookSelection | undefined;
    if (selection !== undefined) validateWorkbookSelection(selection);
    return {
      sql: value.sql,
      executed_sql: executedSql,
      result_settings: executedSql ? (resultSettings ?? null) : null,
      position: executedSql ? (position ?? null) : null,
      json_position: executedSql ? (jsonPosition ?? null) : null,
      result_view: resultView,
      ...(selection ? { workbook_selection: selection } : {}),
      expires_at: value.expires_at,
      updated_at: typeof value.updated_at === "number" ? value.updated_at : 0,
    };
  } catch {
    return null;
  }
}

function _pruneCheckpoints(): void {
  try {
    for (let index = localStorage.length - 1; index >= 0; index--) {
      const key = localStorage.key(index);
      if (!key?.startsWith(DRAFT_STORAGE_PREFIX)) continue;
      const value = _readCheckpoint(localStorage.getItem(key) ?? undefined);
      if (!value || value.expires_at <= Date.now() / 1000) localStorage.removeItem(key);
    }
  } catch {
    // Storage may be blocked; draft persistence must not prevent editing.
  }
}

function _newestCheckpoint(prefix: string, kind: "file" | "workbook"): FileCheckpoint | null {
  const candidates: Array<FileCheckpoint & { key: string }> = [];
  try {
    for (let index = 0; index < localStorage.length; index++) {
      const key = localStorage.key(index);
      if (!key?.startsWith(prefix)) continue;
      const draft = readLocalStorageValue<FileCheckpoint | null>({
        key,
        defaultValue: null,
        deserialize: _readCheckpoint,
      });
      if (
        !draft ||
        draft.expires_at <= Date.now() / 1000 ||
        Boolean(draft.workbook_selection) !== (kind === "workbook")
      )
        continue;
      candidates.push({ ...draft, key });
    }
  } catch {
    return null;
  }
  return _.orderBy(candidates, ["updated_at", "expires_at", "key"], ["desc", "desc", "desc"])[0] ?? null;
}

export { FileViewerRecovery, type WorkbookRecoveryStatus };
