import { readLocalStorageValue, useLocalStorage } from "@mantine/hooks";
import _ from "lodash";
import { useEffect, useRef } from "react";
import type { ViewerController } from "./ViewerController";
import type { JsonPosition, ReaderPosition, ResultSettings, ResultView, ViewerRecovery } from "./types";
import {
  MAX_SQL_CHARACTERS,
  validateJsonPosition,
  validateReaderPosition,
  validateResultSettings,
  validateSql,
} from "./validation";
import { DRAFT_STORAGE_PREFIX, draftStorageKeys, type ViewerDraftIdentity } from "./draftKeys";

type FileCheckpoint = {
  sql: string;
  executed_sql: string | null;
  result_settings: ResultSettings | null;
  position: ReaderPosition | null;
  json_position: JsonPosition | null;
  result_view: ResultView | null;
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
};

/** Recover a file's draft, executed SQL and grid settings within its authenticated lease. */
function FileViewerRecovery({ viewer, recovery, identity, ready }: FileViewerRecoveryProps) {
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
      void viewer.recoverFileQuery({}, controller.signal);
      return () => controller.abort();
    }
    let start = restored.current;
    if (!start || start.viewer !== viewer || start.key !== key) {
      const saved = _newestCheckpoint(prefix);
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
    let previous = viewer.getSnapshot();
    let checkpoint: FileCheckpoint = {
      sql: previous.sqlDraft,
      executed_sql: start.executedSql,
      result_settings: start.settings,
      position: start.position,
      json_position: start.jsonPosition,
      result_view: start.resultView,
      expires_at: expiresAt,
      updated_at: start.updatedAt,
    };
    persist(checkpoint);
    const unsubscribe = viewer.subscribe(() => {
      const next = viewer.getSnapshot();
      const resultChanged = next.queryResult !== previous.queryResult;
      const settingsChanged = next.grid !== previous.grid || next.columns !== previous.columns;
      const positionChanged = next.position !== previous.position;
      const jsonPositionChanged = next.jsonPosition !== previous.jsonPosition;
      const visibleChanged =
        resultChanged || settingsChanged || ((positionChanged || jsonPositionChanged) && next.queryResult !== null);
      const updated: FileCheckpoint = {
        ...checkpoint,
        sql: next.sqlDraft,
        executed_sql: visibleChanged ? (next.queryResult?.sql ?? null) : checkpoint.executed_sql,
        result_settings: visibleChanged ? { grid: next.grid, columns: next.columns } : checkpoint.result_settings,
        position: visibleChanged || positionChanged ? next.position : checkpoint.position,
        json_position:
          resultChanged || jsonPositionChanged || !_.isEqual(next.grid, previous.grid)
            ? next.jsonPosition
            : checkpoint.json_position,
        result_view: next.resultView !== previous.resultView ? next.resultView : checkpoint.result_view,
      };
      const changed = !_.isEqual(updated, checkpoint);
      previous = next;
      if (changed) {
        checkpoint = { ...updated, updated_at: Date.now() };
        persist(checkpoint);
      }
    });
    void viewer.recoverFileQuery(
      {
        sql: start.executedSql ?? undefined,
        settings: start.settings ?? undefined,
        position: start.position ?? undefined,
        jsonPosition: start.jsonPosition,
        resultView: start.resultView,
      },
      controller.signal,
    );
    const timer = setTimeout(
      () => {
        unsubscribe();
        removeCheckpoint();
      },
      Math.max(0, expiresAt * 1000 - Date.now()),
    );
    return () => {
      controller.abort();
      clearTimeout(timer);
      unsubscribe();
    };
  }, [key, prefix, expiresAt, ready, viewer, setCheckpoint, removeCheckpoint]);

  return null;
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
    return {
      sql: value.sql,
      executed_sql: executedSql,
      result_settings: executedSql ? (resultSettings ?? null) : null,
      position: executedSql ? (position ?? null) : null,
      json_position: executedSql ? (jsonPosition ?? null) : null,
      result_view: resultView,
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

function _newestCheckpoint(prefix: string): FileCheckpoint | null {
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
      if (!draft || draft.expires_at <= Date.now() / 1000) continue;
      candidates.push({ ...draft, key });
    }
  } catch {
    return null;
  }
  return _.orderBy(candidates, ["updated_at", "expires_at", "key"], ["desc", "desc", "desc"])[0] ?? null;
}

export { FileViewerRecovery };
