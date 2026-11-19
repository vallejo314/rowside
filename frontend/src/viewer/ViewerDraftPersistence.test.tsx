// @vitest-environment jsdom
import { act, cleanup, render } from "@testing-library/react";
import { afterEach, beforeEach, expect, it, vi } from "vitest";
import { demoApi } from "../api/demoApi";
import { queryRunResponseFactory } from "../api/testFactories";
import { DEFAULT_SQL, ViewerController } from "./ViewerController";
import { ViewerDraftPersistence } from "./ViewerDraftPersistence";
import type { ViewerRecovery } from "./types";
import { draftStorageKeys, type ViewerDraftIdentity } from "./draftKeys";

const REFERENCE = "a".repeat(64);
const IDENTITY = {
  scope: { team_id: "T1", user_id: "U1", file_id: "F1" },
  launch: {
    thread: { channel_id: "C1", thread_ts: "1700000000.000000" },
    message: { channel_id: "C1", message_ts: "1700000000.000001" },
    shared_view_id: null,
  },
} satisfies ViewerDraftIdentity;
const OTHER_IDENTITY = {
  ...IDENTITY,
  launch: { ...IDENTITY.launch, message: { channel_id: "C1", message_ts: "1700000000.000002" } },
} satisfies ViewerDraftIdentity;
const KEY = draftStorageKeys(IDENTITY, REFERENCE).key;

beforeEach(() => {
  vi.stubGlobal("IS_REACT_ACT_ENVIRONMENT", true);
  localStorage.clear();
});
afterEach(() => {
  cleanup();
  localStorage.clear();
  vi.restoreAllMocks();
  vi.useRealTimers();
  vi.unstubAllGlobals();
});

it("restores an unfinished draft after bootstrap without executing it", async () => {
  const run = vi.spyOn(demoApi, "fetchRun");
  const recovery: ViewerRecovery = { reference: REFERENCE, expires_at: Math.floor(Date.now() / 1000) + 600 };
  const first = _readyViewer();
  const initial = render(<ViewerDraftPersistence viewer={first} identity={IDENTITY} recovery={recovery} ready />);
  await act(async () => first.setSqlDraft("SELECT status FROM data WHERE"));
  expect(JSON.parse(localStorage.getItem(KEY)!)).toEqual({
    sql: "SELECT status FROM data WHERE",
    expires_at: recovery.expires_at,
    updated_at: expect.any(Number),
  });
  initial.unmount();
  const next = _readyViewer();
  const reloaded = render(
    <ViewerDraftPersistence viewer={next} identity={IDENTITY} recovery={recovery} ready={false} />,
  );
  expect(next.getSnapshot().sqlDraft).toBe(DEFAULT_SQL);
  reloaded.rerender(<ViewerDraftPersistence viewer={next} identity={IDENTITY} recovery={recovery} ready />);
  expect(next.getSnapshot().sqlDraft).toBe("SELECT status FROM data WHERE");
  expect(run).not.toHaveBeenCalled();
});

it("keeps simultaneous launches separate and preserves an empty draft", async () => {
  const expires_at = Math.floor(Date.now() / 1000) + 600;
  const first = _readyViewer();
  const second = _readyViewer();
  const ui = render(
    <>
      <ViewerDraftPersistence
        viewer={first}
        identity={IDENTITY}
        recovery={{ reference: REFERENCE, expires_at }}
        ready
      />
      <ViewerDraftPersistence
        viewer={second}
        identity={OTHER_IDENTITY}
        recovery={{ reference: "b".repeat(64), expires_at }}
        ready
      />
    </>,
  );
  await act(async () => {
    first.setSqlDraft("");
    second.setSqlDraft("SELECT id FROM data");
  });
  ui.unmount();
  const restored = _readyViewer();
  render(
    <ViewerDraftPersistence
      viewer={restored}
      identity={IDENTITY}
      recovery={{ reference: REFERENCE, expires_at }}
      ready
    />,
  );
  expect(restored.getSnapshot().sqlDraft).toBe("");
});

it("removes expired drafts and stops saving after session expiry", async () => {
  vi.useFakeTimers();
  const expires_at = Math.floor(Date.now() / 1000) + 1;
  const viewer = _readyViewer();
  render(
    <ViewerDraftPersistence
      viewer={viewer}
      identity={IDENTITY}
      recovery={{ reference: REFERENCE, expires_at }}
      ready
    />,
  );
  await act(async () => viewer.setSqlDraft("SELECT status FROM data"));
  await act(async () => vi.advanceTimersByTimeAsync(1000));
  expect(localStorage.getItem(KEY)).toBeNull();
  await act(async () => viewer.setSqlDraft("SELECT id FROM data"));
  expect(localStorage.getItem(KEY)).toBeNull();
});

it("ignores corrupt cache entries and prunes old launches", () => {
  const expires_at = Math.floor(Date.now() / 1000) + 600;
  localStorage.setItem(KEY, "not JSON");
  const old = "rowside:viewer-draft:old";
  localStorage.setItem(old, JSON.stringify({ sql: "SELECT old", expires_at: 1 }));
  const viewer = _readyViewer();
  render(
    <ViewerDraftPersistence
      viewer={viewer}
      identity={IDENTITY}
      recovery={{ reference: REFERENCE, expires_at }}
      ready
    />,
  );
  expect(viewer.getSnapshot().sqlDraft).toBe(DEFAULT_SQL);
  expect(localStorage.getItem(old)).toBeNull();
});

it("keeps the editor usable when browser storage is blocked", async () => {
  vi.spyOn(console, "warn").mockImplementation(() => {});
  vi.spyOn(Storage.prototype, "getItem").mockImplementation(() => {
    throw new Error("blocked");
  });
  vi.spyOn(Storage.prototype, "setItem").mockImplementation(() => {
    throw new Error("blocked");
  });
  const viewer = _readyViewer();
  render(
    <ViewerDraftPersistence
      viewer={viewer}
      identity={IDENTITY}
      recovery={{ reference: REFERENCE, expires_at: Math.floor(Date.now() / 1000) + 600 }}
      ready
    />,
  );
  await act(async () => viewer.setSqlDraft("SELECT id FROM data"));
  expect(viewer.getSnapshot().sqlDraft).toBe("SELECT id FROM data");
});

it("keeps newer edits when persistence mounts late", () => {
  const recovery = { reference: REFERENCE, expires_at: Math.floor(Date.now() / 1000) + 600 };
  localStorage.setItem(KEY, JSON.stringify({ sql: "SELECT stale", expires_at: recovery.expires_at }));
  const viewer = _readyViewer();
  viewer.setSqlDraft("SELECT newer");
  render(<ViewerDraftPersistence viewer={viewer} identity={IDENTITY} recovery={recovery} ready />);
  expect(viewer.getSnapshot().sqlDraft).toBe("SELECT newer");
  expect(JSON.parse(localStorage.getItem(KEY)!).sql).toBe("SELECT newer");
});

it("allows restoration after a background result changes the general revision", async () => {
  const run = vi.spyOn(demoApi, "fetchRun").mockResolvedValue(queryRunResponseFactory.build());
  const viewer = _readyViewer();
  await viewer.loadDefaultQuery();
  const recovery = { reference: REFERENCE, expires_at: Math.floor(Date.now() / 1000) + 600 };
  localStorage.setItem(KEY, JSON.stringify({ sql: "SELECT unfinished WHERE", expires_at: recovery.expires_at }));
  render(<ViewerDraftPersistence viewer={viewer} identity={IDENTITY} recovery={recovery} ready />);
  expect(viewer.getSnapshot().sqlDraft).toBe("SELECT unfinished WHERE");
  expect(viewer.getSnapshot().queryResult?.sql).toBe(DEFAULT_SQL);
  expect(run).toHaveBeenCalledOnce();
});

it("restores across fresh grants without an old lease deleting the newer checkpoint", async () => {
  vi.useFakeTimers();
  vi.setSystemTime(new Date("2026-11-18T12:00:00Z"));
  const now = Math.floor(Date.now() / 1000);
  const first = _readyViewer();
  const oldLease = render(
    <ViewerDraftPersistence
      viewer={first}
      identity={IDENTITY}
      recovery={{ reference: REFERENCE, expires_at: now + 1 }}
      ready
    />,
  );
  await act(async () => first.setSqlDraft("SELECT first"));
  const nextReference = "b".repeat(64);
  const next = _readyViewer();
  const newLease = render(
    <ViewerDraftPersistence
      viewer={next}
      identity={IDENTITY}
      recovery={{ reference: nextReference, expires_at: now + 600 }}
      ready
    />,
  );
  expect(next.getSnapshot().sqlDraft).toBe("SELECT first");
  await act(async () => vi.advanceTimersByTimeAsync(1));
  await act(async () => next.setSqlDraft("SELECT newest"));
  await act(async () => vi.advanceTimersByTimeAsync(1000));
  expect(localStorage.getItem(KEY)).toBeNull();
  expect(JSON.parse(localStorage.getItem(draftStorageKeys(IDENTITY, nextReference).key)!).sql).toBe("SELECT newest");
  oldLease.unmount();
  newLease.unmount();
  const third = _readyViewer();
  render(
    <ViewerDraftPersistence
      viewer={third}
      identity={IDENTITY}
      recovery={{ reference: "c".repeat(64), expires_at: now + 601 }}
      ready
    />,
  );
  expect(third.getSnapshot().sqlDraft).toBe("SELECT newest");
});

it("retains per-launch isolation when no clicked message is verified", async () => {
  const identity = { scope: IDENTITY.scope };
  const expires_at = Math.floor(Date.now() / 1000) + 600;
  const first = _readyViewer();
  const ui = render(
    <ViewerDraftPersistence viewer={first} identity={identity} recovery={{ reference: REFERENCE, expires_at }} ready />,
  );
  await act(async () => first.setSqlDraft("SELECT first"));
  ui.unmount();
  const second = _readyViewer();
  render(
    <ViewerDraftPersistence
      viewer={second}
      identity={identity}
      recovery={{ reference: "b".repeat(64), expires_at }}
      ready
    />,
  );
  expect(second.getSnapshot().sqlDraft).toBe(DEFAULT_SQL);
});

it.each([
  { name: "workspace", identity: { ...IDENTITY, scope: { ...IDENTITY.scope, team_id: "T2" } } },
  { name: "user", identity: { ...IDENTITY, scope: { ...IDENTITY.scope, user_id: "U2" } } },
  { name: "file", identity: { ...IDENTITY, scope: { ...IDENTITY.scope, file_id: "F2" } } },
  { name: "card", identity: OTHER_IDENTITY },
  { name: "shared target", identity: { ...IDENTITY, launch: { ...IDENTITY.launch, shared_view_id: "b".repeat(32) } } },
])("does not restore another $name's checkpoint", async ({ identity }) => {
  const expires_at = Math.floor(Date.now() / 1000) + 600;
  const first = _readyViewer();
  const initial = render(
    <ViewerDraftPersistence viewer={first} identity={IDENTITY} recovery={{ reference: REFERENCE, expires_at }} ready />,
  );
  await act(async () => first.setSqlDraft("SELECT private_draft"));
  initial.unmount();
  const other = _readyViewer(identity.scope.file_id);
  render(
    <ViewerDraftPersistence
      viewer={other}
      identity={identity}
      recovery={{ reference: "b".repeat(64), expires_at }}
      ready
    />,
  );
  expect(other.getSnapshot().sqlDraft).toBe(DEFAULT_SQL);
});

function _readyViewer(fileId = IDENTITY.scope.file_id): ViewerController {
  const viewer = new ViewerController(demoApi);
  viewer.bindSource(fileId);
  void viewer.initializeView(null);
  return viewer;
}
