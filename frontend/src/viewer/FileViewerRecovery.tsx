import { readLocalStorageValue, useLocalStorage } from "@mantine/hooks";
import _ from "lodash";
import { useEffect, useRef } from "react";
import type { ViewerController } from "./ViewerController";
import type { ViewerRecovery } from "./types";
import { MAX_SQL_CHARACTERS, validateSql } from "./validation";
import { DRAFT_STORAGE_PREFIX, draftStorageKeys, type ViewerDraftIdentity } from "./draftKeys";

type FileCheckpoint = { sql: string; executed_sql: string | null; expires_at: number; updated_at: number };
type RecoveryStart = { viewer: ViewerController; key: string; executedSql: string | null; updatedAt: number };
type FileViewerRecoveryProps = {
  viewer: ViewerController;
  recovery: ViewerRecovery;
  identity: ViewerDraftIdentity;
  ready: boolean;
};

/** Recover a file's draft and executed SQL, with storage scoped to each authenticated lease. */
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
      void viewer.recoverFileQuery(undefined, controller.signal);
      return () => controller.abort();
    }
    let start = restored.current;
    if (!start || start.viewer !== viewer || start.key !== key) {
      const saved = _newestCheckpoint(prefix);
      const outcome = saved ? viewer.restoreSqlDraft(saved.sql) : null;
      const accepted = outcome?.status === "success" ? saved : null;
      start = {
        viewer,
        key,
        executedSql: accepted?.executed_sql ?? viewer.getSnapshot().queryResult?.sql ?? null,
        updatedAt: accepted ? accepted.updated_at : Date.now(),
      };
      restored.current = start;
    }
    const persist = (sql: string, executedSql: string | null, updatedAt = Date.now()) => {
      if (sql.length > MAX_SQL_CHARACTERS || expiresAt <= Date.now() / 1000) removeCheckpoint();
      else setCheckpoint({ sql, executed_sql: executedSql, expires_at: expiresAt, updated_at: updatedAt });
    };
    let previous = viewer.getSnapshot();
    let executedSql = start.executedSql;
    persist(previous.sqlDraft, executedSql, start.updatedAt);
    const unsubscribe = viewer.subscribe(() => {
      const next = viewer.getSnapshot();
      const nextExecuted = next.queryResult !== previous.queryResult ? (next.queryResult?.sql ?? null) : executedSql;
      const changed = next.sqlDraft !== previous.sqlDraft || nextExecuted !== executedSql;
      previous = next;
      executedSql = nextExecuted;
      if (changed) persist(next.sqlDraft, executedSql);
    });
    void viewer.recoverFileQuery(start.executedSql ?? undefined, controller.signal);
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
    return {
      sql: value.sql,
      executed_sql: executedSql,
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
