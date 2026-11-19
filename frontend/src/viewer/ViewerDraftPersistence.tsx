import { readLocalStorageValue, useLocalStorage } from "@mantine/hooks";
import { useEffect } from "react";
import type { ViewerController } from "./ViewerController";
import type { ViewerRecovery } from "./types";
import { MAX_SQL_CHARACTERS } from "./validation";

const STORAGE_PREFIX = "rowside:viewer-draft:";
type StoredDraft = { sql: string; expires_at: number };
type ViewerDraftPersistenceProps = { viewer: ViewerController; recovery: ViewerRecovery; ready: boolean };

/** Restore a file draft after startup and retain edits only for the active launch. */
function ViewerDraftPersistence({ viewer, recovery, ready }: ViewerDraftPersistenceProps) {
  const key = `${STORAGE_PREFIX}${recovery.reference}`;
  const [, setDraft, removeDraft] = useLocalStorage<StoredDraft | null>({
    key,
    defaultValue: null,
    getInitialValueInEffect: false,
    sync: false,
    deserialize: _readDraft,
  });
  const expiresAt = recovery.expires_at;

  useEffect(() => {
    if (!ready) return;
    _pruneDrafts();
    if (expiresAt <= Date.now() / 1000) {
      removeDraft();
      return;
    }
    const saved = readLocalStorageValue<StoredDraft | null>({ key, defaultValue: null, deserialize: _readDraft });
    if (saved?.expires_at === expiresAt) viewer.restoreSqlDraft(saved.sql);
    else if (saved) removeDraft();
    const persist = (sql: string) => {
      if (sql.length > MAX_SQL_CHARACTERS || expiresAt <= Date.now() / 1000) removeDraft();
      else setDraft({ sql, expires_at: expiresAt });
    };
    let previous = viewer.getSnapshot().sqlDraft;
    persist(previous);
    const unsubscribe = viewer.subscribe(() => {
      const sql = viewer.getSnapshot().sqlDraft;
      if (sql === previous) return;
      previous = sql;
      persist(sql);
    });
    const timer = setTimeout(
      () => {
        unsubscribe();
        removeDraft();
      },
      Math.max(0, expiresAt * 1000 - Date.now()),
    );
    return () => {
      clearTimeout(timer);
      unsubscribe();
    };
  }, [key, expiresAt, ready, viewer, setDraft, removeDraft]);

  return null;
}

function _readDraft(raw: string | undefined): StoredDraft | null {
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
    return { sql: value.sql, expires_at: value.expires_at };
  } catch {
    return null;
  }
}

function _pruneDrafts(): void {
  try {
    for (let index = localStorage.length - 1; index >= 0; index--) {
      const key = localStorage.key(index);
      if (!key?.startsWith(STORAGE_PREFIX)) continue;
      const value = _readDraft(localStorage.getItem(key) ?? undefined);
      if (!value || value.expires_at <= Date.now() / 1000) localStorage.removeItem(key);
    }
  } catch {
    // Storage may be blocked; draft persistence must not prevent editing.
  }
}

export { ViewerDraftPersistence };
