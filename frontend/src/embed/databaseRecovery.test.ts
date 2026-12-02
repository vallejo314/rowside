// @vitest-environment jsdom
import { afterEach, beforeEach, expect, it, vi } from "vitest";
import type { DatabaseLaunch, DatabaseResultDefinition } from "../database/types";
import { createDatabaseRecovery, pruneDatabaseRecovery, recoveryRevision } from "./databaseRecovery";

const SCOPE = { team_id: "T1", user_id: "U1" };
const LAUNCH: DatabaseLaunch = {
  resource_id: null,
  initial_view: null,
  launch: {
    thread: { channel_id: "C1", thread_ts: "10.010" },
    message: { channel_id: "C1", message_ts: "11.010" },
    shared_view_id: null,
  },
};
const RESOURCE = { id: "warehouse", kind: "postgres" } as const;
const DEFINITION: DatabaseResultDefinition = {
  sql: "SELECT original",
  mode: "json",
  grid: { sorts: [], filters: {} },
  columns: [],
  tablePosition: null,
  jsonPosition: null,
  pagePosition: null,
};

beforeEach(() => {
  localStorage.clear();
  vi.setSystemTime(80_000);
});

afterEach(() => {
  vi.useRealTimers();
  vi.restoreAllMocks();
});

it("isolates drafts by the exact message, authenticated user and workspace, resource and engine", () => {
  const lease = { reference: "a".repeat(64), expires_at: 100 };
  const recovery = createDatabaseRecovery(SCOPE, LAUNCH, lease)!;
  recovery.writeDraft(RESOURCE, { revision: recoveryRevision(), value: "SELECT retained WHERE" });
  expect(recovery.readDraft(RESOURCE)?.value).toBe("SELECT retained WHERE");
  expect(recovery.readDraft({ ...RESOURCE, id: "archive" })).toBeNull();
  expect(recovery.readDraft({ ...RESOURCE, kind: "starrocks" })).toBeNull();
  expect(createDatabaseRecovery({ ...SCOPE, user_id: "U2" }, LAUNCH, lease)?.readDraft(RESOURCE)).toBeNull();
  expect(createDatabaseRecovery({ ...SCOPE, team_id: "T2" }, LAUNCH, lease)?.readDraft(RESOURCE)).toBeNull();
  const sameThread = { ...LAUNCH, launch: { ...LAUNCH.launch, message: { channel_id: "C1", message_ts: "12.010" } } };
  expect(createDatabaseRecovery(SCOPE, sameThread, lease)?.readDraft(RESOURCE)).toBeNull();
  const shared = { ...LAUNCH, launch: { ...LAUNCH.launch, shared_view_id: "a".repeat(32) } };
  expect(createDatabaseRecovery(SCOPE, shared, lease)).toBeNull();
});

it("uses the lease only when message context is unavailable", () => {
  const unlocated = { ...LAUNCH, launch: { ...LAUNCH.launch, message: null } };
  const lease = { reference: "a".repeat(64), expires_at: 100 };
  createDatabaseRecovery(SCOPE, unlocated, lease)?.writeSelection({ revision: recoveryRevision(), value: RESOURCE });
  expect(createDatabaseRecovery(SCOPE, unlocated, lease)?.readSelection()?.value).toEqual(RESOURCE);
  expect(createDatabaseRecovery(SCOPE, unlocated, { ...lease, reference: "b".repeat(64) })?.readSelection()).toBeNull();
});

it("keeps a fresh lease's copy after the original expires and rejects expired writes", () => {
  const older = createDatabaseRecovery(SCOPE, LAUNCH, { reference: "a".repeat(64), expires_at: 100 })!;
  const newer = createDatabaseRecovery(SCOPE, LAUNCH, { reference: "b".repeat(64), expires_at: 120 })!;
  older.writeDraft(RESOURCE, { revision: recoveryRevision(), value: "" });
  const saved = newer.readDraft(RESOURCE);
  expect(saved?.value).toBe("");
  newer.writeDraft(RESOURCE, saved!);
  vi.setSystemTime(99_999);
  expect(older.millisecondsUntilExpiry()).toBe(1);
  expect(older.isActive()).toBe(true);
  vi.setSystemTime(100_000);
  expect(older.isActive()).toBe(false);
  older.expire();
  older.writeDraft(RESOURCE, { revision: recoveryRevision(), value: "late" });
  expect(localStorage.length).toBe(1);
  expect(newer.readDraft(RESOURCE)?.value).toBe("");
  vi.setSystemTime(120_000);
  pruneDatabaseRecovery();
  expect(localStorage.length).toBe(0);
});

it("keeps a newer draft and cleared selection when another tab finishes writing later on the same lease", () => {
  const lease = { reference: "a".repeat(64), expires_at: 100 };
  const older = createDatabaseRecovery(SCOPE, LAUNCH, lease)!;
  const newer = createDatabaseRecovery(SCOPE, LAUNCH, lease)!;
  const setItem = Storage.prototype.setItem;
  let duringWrite: (() => void) | undefined;
  vi.spyOn(Storage.prototype, "setItem").mockImplementation(function (this: Storage, key, value) {
    const write = duringWrite;
    duringWrite = undefined;
    write?.();
    setItem.call(this, key, value);
  });

  duringWrite = () => newer.writeDraft(RESOURCE, { revision: recoveryRevision(), value: "SELECT newer" });
  older.writeDraft(RESOURCE, { revision: recoveryRevision(), value: "SELECT older" });
  expect(older.readDraft(RESOURCE)?.value).toBe("SELECT newer");

  duringWrite = () => newer.writeSelection({ revision: recoveryRevision(), value: null });
  older.writeSelection({ revision: recoveryRevision(), value: RESOURCE });
  expect(older.readSelection()?.value).toBeNull();

  vi.setSystemTime(100_000);
  older.expire();
  expect(localStorage.length).toBe(0);
});

it("uses the most recent valid source choice after a clearing lease expires", () => {
  const clearingLease = createDatabaseRecovery(SCOPE, LAUNCH, { reference: "a".repeat(64), expires_at: 100 })!;
  const laterExpiry = createDatabaseRecovery(SCOPE, LAUNCH, { reference: "b".repeat(64), expires_at: 120 })!;
  clearingLease.writeSelection({ revision: recoveryRevision(), value: RESOURCE });
  laterExpiry.writeSelection(clearingLease.readSelection()!);
  vi.setSystemTime(90_000);
  clearingLease.writeSelection({ revision: recoveryRevision(), value: null });
  expect(laterExpiry.readSelection()?.value).toBeNull();

  vi.setSystemTime(100_000);
  clearingLease.expire();
  expect(laterExpiry.readSelection()?.value).toEqual(RESOURCE);
});

it("keeps the latest observation of a scroll gesture after a newer lease copies it", () => {
  const older = createDatabaseRecovery(SCOPE, LAUNCH, { reference: "a".repeat(64), expires_at: 100 })!;
  const newer = createDatabaseRecovery(SCOPE, LAUNCH, { reference: "b".repeat(64), expires_at: 120 })!;
  const execution = recoveryRevision();
  older.writeResult(RESOURCE, { revision: execution, value: { execution, definition: DEFINITION } });

  const gesture = recoveryRevision();
  older.updateResult(RESOURCE, execution, gesture, (definition) => ({
    ...definition,
    jsonPosition: { row: 25, offset: 0.1 },
  }));
  newer.writeResult(RESOURCE, older.readResult(RESOURCE)!);
  older.updateResult(RESOURCE, execution, gesture, (definition) => ({
    ...definition,
    jsonPosition: { row: 26, offset: 0.2 },
  }));
  expect(newer.readResult(RESOURCE)?.value.definition?.jsonPosition).toEqual({ row: 26, offset: 0.2 });
});

it("retains a draft and suppresses older SQL when the latest result is too large to store", () => {
  const original = createDatabaseRecovery(SCOPE, LAUNCH, { reference: "a".repeat(64), expires_at: 100 })!;
  const execution = recoveryRevision();
  original.writeResult(RESOURCE, { revision: execution, value: { execution, definition: DEFINITION } });
  original.writeDraft(RESOURCE, { revision: recoveryRevision(), value: "SELECT unfinished WHERE" });

  const newer = recoveryRevision();
  original.writeResult(RESOURCE, {
    revision: newer,
    value: {
      execution: newer,
      definition: {
        ...DEFINITION,
        sql: "SELECT latest",
        grid: { sorts: [], filters: { label: { kind: "text", operator: "contains", value: "a".repeat(256 * 1024) } } },
      },
    },
  });

  const next = createDatabaseRecovery(SCOPE, LAUNCH, { reference: "b".repeat(64), expires_at: 120 })!;
  expect(next.readResult(RESOURCE)?.value).toEqual({ execution: newer, definition: null });
  expect(next.readDraft(RESOURCE)?.value).toBe("SELECT unfinished WHERE");
});

it("ignores malformed storage and allows storage access to fail", () => {
  const recovery = createDatabaseRecovery(SCOPE, LAUNCH, { reference: "a".repeat(64), expires_at: 100 })!;
  recovery.writeDraft(RESOURCE, { revision: recoveryRevision(), value: "first" });
  localStorage.setItem(localStorage.key(0)!, "{invalid");
  expect(recovery.readDraft(RESOURCE)).toBeNull();

  vi.spyOn(Storage.prototype, "getItem").mockImplementation(() => {
    throw new Error("Blocked");
  });
  vi.spyOn(Storage.prototype, "setItem").mockImplementation(() => {
    throw new Error("Blocked");
  });
  expect(recovery.readDraft(RESOURCE)).toBeNull();
  expect(() => recovery.writeDraft(RESOURCE, { revision: recoveryRevision(), value: "second" })).not.toThrow();
});
