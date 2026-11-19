import { readLocalStorageValue, useLocalStorage } from "@mantine/hooks";
import _ from "lodash";
import { useEffect } from "react";
import type { ViewerController } from "./ViewerController";
import type { ViewerRecovery } from "./types";
import { MAX_SQL_CHARACTERS } from "./validation";
import { DRAFT_STORAGE_PREFIX, draftStorageKeys, type ViewerDraftIdentity } from "./draftKeys";

type StoredDraft = { sql: string; expires_at: number; updated_at: number };
type ViewerDraftPersistenceProps = {
  viewer: ViewerController;
  recovery: ViewerRecovery;
  identity: ViewerDraftIdentity;
  ready: boolean;
};

/** Restore a verified reader's draft while keeping authenticated leases separate. */
function ViewerDraftPersistence({ viewer, recovery, identity, ready }: ViewerDraftPersistenceProps) {
  const { prefix, key } = draftStorageKeys(identity, recovery.reference);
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
    const saved = _newestDraft(prefix);
    const restored = saved ? viewer.restoreSqlDraft(saved.sql) : null;
    const persist = (sql: string, updatedAt = Date.now()) => {
      if (sql.length > MAX_SQL_CHARACTERS || expiresAt <= Date.now() / 1000) removeDraft();
      else setDraft({ sql, expires_at: expiresAt, updated_at: updatedAt });
    };
    let previous = viewer.getSnapshot().sqlDraft;
    persist(previous, saved && restored?.status === "success" ? saved.updated_at : Date.now());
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
  }, [key, prefix, expiresAt, ready, viewer, setDraft, removeDraft]);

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
    if (
      value.updated_at !== undefined &&
      (typeof value.updated_at !== "number" || !Number.isSafeInteger(value.updated_at) || value.updated_at < 0)
    )
      return null;
    return {
      sql: value.sql,
      expires_at: value.expires_at,
      updated_at: typeof value.updated_at === "number" ? value.updated_at : 0,
    };
  } catch {
    return null;
  }
}

function _pruneDrafts(): void {
  try {
    for (let index = localStorage.length - 1; index >= 0; index--) {
      const key = localStorage.key(index);
      if (!key?.startsWith(DRAFT_STORAGE_PREFIX)) continue;
      const value = _readDraft(localStorage.getItem(key) ?? undefined);
      if (!value || value.expires_at <= Date.now() / 1000) localStorage.removeItem(key);
    }
  } catch {
    // Storage may be blocked; draft persistence must not prevent editing.
  }
}

function _newestDraft(prefix: string): StoredDraft | null {
  const candidates: Array<StoredDraft & { key: string }> = [];
  try {
    for (let index = 0; index < localStorage.length; index++) {
      const key = localStorage.key(index);
      if (!key?.startsWith(prefix)) continue;
      const draft = readLocalStorageValue<StoredDraft | null>({ key, defaultValue: null, deserialize: _readDraft });
      if (!draft || draft.expires_at <= Date.now() / 1000) continue;
      candidates.push({ ...draft, key });
    }
  } catch {
    return null;
  }
  return _.orderBy(candidates, ["updated_at", "expires_at", "key"], ["desc", "desc", "desc"])[0] ?? null;
}

export { ViewerDraftPersistence };
