// @vitest-environment jsdom
import { act, cleanup, render } from "@testing-library/react";
import { afterEach, beforeEach, expect, it, vi } from "vitest";
import { demoApi } from "../api/demoApi";
import { queryRunResponseFactory } from "../api/testFactories";
import { DEFAULT_SQL, ViewerController } from "./ViewerController";
import { ViewerDraftPersistence } from "./ViewerDraftPersistence";
import type { ViewerRecovery } from "./types";

const REFERENCE = "a".repeat(64);
const KEY = `rowside:viewer-draft:${REFERENCE}`;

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
  const initial = render(<ViewerDraftPersistence viewer={first} recovery={recovery} ready />);
  await act(async () => first.setSqlDraft("SELECT status FROM data WHERE"));
  expect(JSON.parse(localStorage.getItem(KEY)!)).toEqual({
    sql: "SELECT status FROM data WHERE",
    expires_at: recovery.expires_at,
  });
  initial.unmount();
  const next = _readyViewer();
  const reloaded = render(<ViewerDraftPersistence viewer={next} recovery={recovery} ready={false} />);
  expect(next.getSnapshot().sqlDraft).toBe(DEFAULT_SQL);
  reloaded.rerender(<ViewerDraftPersistence viewer={next} recovery={recovery} ready />);
  expect(next.getSnapshot().sqlDraft).toBe("SELECT status FROM data WHERE");
  expect(run).not.toHaveBeenCalled();
});

it("keeps simultaneous launches separate and preserves an empty draft", async () => {
  const expires_at = Math.floor(Date.now() / 1000) + 600;
  const first = _readyViewer();
  const second = _readyViewer();
  const ui = render(
    <>
      <ViewerDraftPersistence viewer={first} recovery={{ reference: REFERENCE, expires_at }} ready />
      <ViewerDraftPersistence viewer={second} recovery={{ reference: "b".repeat(64), expires_at }} ready />
    </>,
  );
  await act(async () => {
    first.setSqlDraft("");
    second.setSqlDraft("SELECT id FROM data");
  });
  ui.unmount();
  const restored = _readyViewer();
  render(<ViewerDraftPersistence viewer={restored} recovery={{ reference: REFERENCE, expires_at }} ready />);
  expect(restored.getSnapshot().sqlDraft).toBe("");
});

it("removes expired drafts and stops saving after session expiry", async () => {
  vi.useFakeTimers();
  const expires_at = Math.floor(Date.now() / 1000) + 1;
  const viewer = _readyViewer();
  render(<ViewerDraftPersistence viewer={viewer} recovery={{ reference: REFERENCE, expires_at }} ready />);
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
  render(<ViewerDraftPersistence viewer={viewer} recovery={{ reference: REFERENCE, expires_at }} ready />);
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
  render(<ViewerDraftPersistence viewer={viewer} recovery={recovery} ready />);
  expect(viewer.getSnapshot().sqlDraft).toBe("SELECT newer");
  expect(JSON.parse(localStorage.getItem(KEY)!).sql).toBe("SELECT newer");
});

it("allows restoration after a background result changes the general revision", async () => {
  const run = vi.spyOn(demoApi, "fetchRun").mockResolvedValue(queryRunResponseFactory.build());
  const viewer = _readyViewer();
  await viewer.loadDefaultQuery();
  const recovery = { reference: REFERENCE, expires_at: Math.floor(Date.now() / 1000) + 600 };
  localStorage.setItem(KEY, JSON.stringify({ sql: "SELECT unfinished WHERE", expires_at: recovery.expires_at }));
  render(<ViewerDraftPersistence viewer={viewer} recovery={recovery} ready />);
  expect(viewer.getSnapshot().sqlDraft).toBe("SELECT unfinished WHERE");
  expect(viewer.getSnapshot().queryResult?.sql).toBe(DEFAULT_SQL);
  expect(run).toHaveBeenCalledOnce();
});

function _readyViewer(): ViewerController {
  const viewer = new ViewerController(demoApi);
  void viewer.initializeView(null);
  return viewer;
}
