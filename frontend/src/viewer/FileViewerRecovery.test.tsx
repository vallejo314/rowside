// @vitest-environment jsdom
import { act, cleanup, render, waitFor } from "@testing-library/react";
import { StrictMode, useEffect } from "react";
import { afterEach, beforeEach, expect, it, vi } from "vitest";
import { demoApi } from "../api/demoApi";
import { queryRunResponseFactory } from "../api/testFactories";
import { DEFAULT_SQL, ViewerController } from "./ViewerController";
import { FileViewerRecovery } from "./FileViewerRecovery";
import type { JsonPosition, ResultSettings, ViewerRecovery } from "./types";
import { draftStorageKeys, type ViewerDraftIdentity } from "./draftKeys";
import { savedViewFactory } from "./testFactories";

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
const SETTINGS: ResultSettings = {
  grid: {
    sorts: [{ column: "id", direction: "desc" }],
    filters: { status: { kind: "values", values: ["pending"] } },
  },
  columns: [
    { column: "status", data_type: "VARCHAR", width: 240, flex: null, hidden: false, pinned: "left" },
    { column: "id", data_type: "INTEGER", width: 160, flex: null, hidden: true, pinned: null },
  ],
};
const FILTERED_RESULT = {
  columns: [
    { name: "id", data_type: "INTEGER" },
    { name: "status", data_type: "VARCHAR" },
  ],
  rows: [[9, "pending"]],
};

beforeEach(() => {
  vi.stubGlobal("IS_REACT_ACT_ENVIRONMENT", true);
  localStorage.clear();
  vi.spyOn(demoApi, "fetchRun").mockResolvedValue(queryRunResponseFactory.build());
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
  const initial = render(<FileViewerRecovery viewer={first} identity={IDENTITY} recovery={recovery} ready />);
  await act(async () => first.setSqlDraft("SELECT status FROM data WHERE"));
  expect(JSON.parse(localStorage.getItem(KEY)!)).toEqual({
    sql: "SELECT status FROM data WHERE",
    executed_sql: DEFAULT_SQL,
    result_settings: { grid: { sorts: [], filters: {} }, columns: expect.any(Array) },
    position: null,
    json_position: null,
    result_view: "table",
    expires_at: recovery.expires_at,
    updated_at: expect.any(Number),
  });
  initial.unmount();
  const next = _readyViewer();
  const reloaded = render(<FileViewerRecovery viewer={next} identity={IDENTITY} recovery={recovery} ready={false} />);
  expect(next.getSnapshot().sqlDraft).toBe(DEFAULT_SQL);
  reloaded.rerender(<FileViewerRecovery viewer={next} identity={IDENTITY} recovery={recovery} ready />);
  expect(next.getSnapshot().sqlDraft).toBe("SELECT status FROM data WHERE");
  expect(run.mock.calls.map(([request]) => request.sql)).toEqual([DEFAULT_SQL, DEFAULT_SQL]);
});

it("restores JSON selection across grants while keeping a newer draft separate", async () => {
  const recovery = { reference: REFERENCE, expires_at: Math.floor(Date.now() / 1000) + 600 };
  const first = _readyViewer();
  const initial = render(<FileViewerRecovery viewer={first} identity={IDENTITY} recovery={recovery} ready />);
  await waitFor(() => expect(first.getSnapshot().queryResult).not.toBeNull());
  await act(async () => {
    first.setResultView("json");
    first.setSqlDraft("SELECT unfinished WHERE");
  });
  expect(JSON.parse(localStorage.getItem(KEY)!).result_view).toBe("json");
  initial.unmount();
  const next = _readyViewer();
  render(
    <FileViewerRecovery
      viewer={next}
      identity={IDENTITY}
      recovery={{ ...recovery, reference: "b".repeat(64) }}
      ready
    />,
  );
  await waitFor(() => expect(next.getSnapshot().queryResult).not.toBeNull());
  expect(next.getSnapshot().resultView).toBe("json");
  expect(next.getSnapshot().sqlDraft).toBe("SELECT unfinished WHERE");
});

it("keeps a view selected while a recovered query is pending", async () => {
  const recovery = { reference: REFERENCE, expires_at: Math.floor(Date.now() / 1000) + 600 };
  localStorage.setItem(
    KEY,
    JSON.stringify({ sql: DEFAULT_SQL, executed_sql: DEFAULT_SQL, result_view: "json", ...recovery }),
  );
  let finish!: (response: ReturnType<typeof queryRunResponseFactory.build>) => void;
  vi.mocked(demoApi.fetchRun).mockImplementationOnce(
    () =>
      new Promise((resolve) => {
        finish = resolve;
      }),
  );
  const viewer = _readyViewer();
  render(<FileViewerRecovery viewer={viewer} identity={IDENTITY} recovery={recovery} ready />);
  expect(viewer.getSnapshot().resultView).toBe("json");
  await act(async () => {
    viewer.setResultView("table");
    finish(queryRunResponseFactory.build());
  });
  await waitFor(() => expect(viewer.getSnapshot().queryResult).not.toBeNull());
  expect(viewer.getSnapshot().resultView).toBe("table");
  expect(JSON.parse(localStorage.getItem(KEY)!).result_view).toBe("table");
});

it("keeps a newer view choice when persistence mounts after source metadata", () => {
  const recovery = { reference: REFERENCE, expires_at: Math.floor(Date.now() / 1000) + 600 };
  localStorage.setItem(
    KEY,
    JSON.stringify({ sql: "SELECT old", executed_sql: "SELECT old", result_view: "table", ...recovery }),
  );
  const viewer = _readyViewer();
  viewer.setResultView("json");
  render(<FileViewerRecovery viewer={viewer} identity={IDENTITY} recovery={recovery} ready />);
  expect(viewer.getSnapshot().resultView).toBe("json");
  expect(viewer.getSnapshot().sqlDraft).toBe(DEFAULT_SQL);
  expect(JSON.parse(localStorage.getItem(KEY)!).result_view).toBe("json");
});

it("keeps simultaneous launches separate and preserves an empty draft", async () => {
  const expires_at = Math.floor(Date.now() / 1000) + 600;
  const first = _readyViewer();
  const second = _readyViewer();
  const ui = render(
    <>
      <FileViewerRecovery viewer={first} identity={IDENTITY} recovery={{ reference: REFERENCE, expires_at }} ready />
      <FileViewerRecovery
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
    <FileViewerRecovery viewer={restored} identity={IDENTITY} recovery={{ reference: REFERENCE, expires_at }} ready />,
  );
  expect(restored.getSnapshot().sqlDraft).toBe("");
});

it("removes expired drafts and stops saving after session expiry", async () => {
  vi.useFakeTimers();
  const expires_at = Math.floor(Date.now() / 1000) + 1;
  const viewer = _readyViewer();
  render(
    <FileViewerRecovery viewer={viewer} identity={IDENTITY} recovery={{ reference: REFERENCE, expires_at }} ready />,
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
    <FileViewerRecovery viewer={viewer} identity={IDENTITY} recovery={{ reference: REFERENCE, expires_at }} ready />,
  );
  expect(viewer.getSnapshot().sqlDraft).toBe(DEFAULT_SQL);
  expect(localStorage.getItem(old)).toBeNull();
});

it("ignores an expired checkpoint and still surfaces the API's session error", async () => {
  const recovery = { reference: REFERENCE, expires_at: 1 };
  localStorage.setItem(KEY, JSON.stringify({ sql: "SELECT old", executed_sql: "SELECT old", ...recovery }));
  vi.mocked(demoApi.fetchRun).mockRejectedValueOnce(new Error("Viewer session expired"));
  const viewer = _readyViewer();
  render(<FileViewerRecovery viewer={viewer} identity={IDENTITY} recovery={recovery} ready />);
  await waitFor(() => expect(viewer.getSnapshot().startupError).toBe("Viewer session expired"));
  expect(viewer.getSnapshot().sqlDraft).toBe(DEFAULT_SQL);
  expect(localStorage.getItem(KEY)).toBeNull();
  expect(vi.mocked(demoApi.fetchRun).mock.calls.map(([request]) => request.sql)).toEqual([DEFAULT_SQL]);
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
    <FileViewerRecovery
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
  render(<FileViewerRecovery viewer={viewer} identity={IDENTITY} recovery={recovery} ready />);
  expect(viewer.getSnapshot().sqlDraft).toBe("SELECT newer");
  expect(JSON.parse(localStorage.getItem(KEY)!).sql).toBe("SELECT newer");
});

it("allows restoration after a background result changes the general revision", async () => {
  const run = vi.spyOn(demoApi, "fetchRun").mockResolvedValue(queryRunResponseFactory.build());
  const viewer = _readyViewer();
  await viewer.loadInitialQuery();
  const recovery = { reference: REFERENCE, expires_at: Math.floor(Date.now() / 1000) + 600 };
  localStorage.setItem(KEY, JSON.stringify({ sql: "SELECT unfinished WHERE", expires_at: recovery.expires_at }));
  render(<FileViewerRecovery viewer={viewer} identity={IDENTITY} recovery={recovery} ready />);
  expect(viewer.getSnapshot().sqlDraft).toBe("SELECT unfinished WHERE");
  expect(viewer.getSnapshot().queryResult?.sql).toBe(DEFAULT_SQL);
  expect(run).toHaveBeenCalledOnce();
});

it("reruns the last successful SQL while preserving a separate unfinished draft", async () => {
  const recovery = { reference: REFERENCE, expires_at: Math.floor(Date.now() / 1000) + 600 };
  const run = vi.mocked(demoApi.fetchRun);
  const first = _readyViewer();
  const initial = render(<FileViewerRecovery viewer={first} identity={IDENTITY} recovery={recovery} ready />);
  await waitFor(() => expect(first.getSnapshot().queryResult).not.toBeNull());
  await act(async () => {
    first.setSqlDraft("SELECT id FROM data LIMIT 1");
    await first.runQuery();
    first.setSqlDraft("SELECT status FROM data WHERE");
  });
  expect(JSON.parse(localStorage.getItem(KEY)!)).toEqual({
    sql: "SELECT status FROM data WHERE",
    executed_sql: "SELECT id FROM data LIMIT 1",
    result_settings: { grid: { sorts: [], filters: {} }, columns: expect.any(Array) },
    position: null,
    json_position: null,
    result_view: "table",
    expires_at: recovery.expires_at,
    updated_at: expect.any(Number),
  });
  initial.unmount();
  const next = _readyViewer();
  render(
    <FileViewerRecovery
      viewer={next}
      identity={IDENTITY}
      recovery={{ ...recovery, reference: "b".repeat(64) }}
      ready
    />,
  );
  await waitFor(() => expect(next.getSnapshot().queryResult?.sql).toBe("SELECT id FROM data LIMIT 1"));
  expect(next.getSnapshot().sqlDraft).toBe("SELECT status FROM data WHERE");
  expect(run.mock.calls.map(([request]) => request.sql)).toEqual([
    DEFAULT_SQL,
    "SELECT id FROM data LIMIT 1",
    "SELECT id FROM data LIMIT 1",
  ]);
});

it("retains the previous successful query when a newer Run fails", async () => {
  const recovery = { reference: REFERENCE, expires_at: Math.floor(Date.now() / 1000) + 600 };
  const viewer = _readyViewer();
  const ui = render(<FileViewerRecovery viewer={viewer} identity={IDENTITY} recovery={recovery} ready />);
  await waitFor(() => expect(viewer.getSnapshot().queryResult).not.toBeNull());
  vi.mocked(demoApi.fetchRun).mockRejectedValueOnce(new Error("Unknown column"));
  await act(async () => {
    viewer.setSqlDraft("SELECT missing FROM data");
    expect((await viewer.runQuery()).status).toBe("error");
  });
  ui.unmount();
  const next = _readyViewer();
  render(<FileViewerRecovery viewer={next} identity={IDENTITY} recovery={recovery} ready />);
  await waitFor(() => expect(next.getSnapshot().queryResult?.sql).toBe(DEFAULT_SQL));
  expect(next.getSnapshot().sqlDraft).toBe("SELECT missing FROM data");
  expect(vi.mocked(demoApi.fetchRun).mock.calls.map(([request]) => request.sql)).toEqual([
    DEFAULT_SQL,
    "SELECT missing FROM data",
    DEFAULT_SQL,
  ]);
});

it("restores filters, sort priority and column layout across grants and retains a later filter reset", async () => {
  vi.mocked(demoApi.fetchRun).mockResolvedValue(queryRunResponseFactory.build({ block: FILTERED_RESULT }));
  const recovery = { reference: REFERENCE, expires_at: Math.floor(Date.now() / 1000) + 600 };
  const first = _readyViewer();
  const initial = render(<FileViewerRecovery viewer={first} identity={IDENTITY} recovery={recovery} ready />);
  await waitFor(() => expect(first.getSnapshot().queryResult).not.toBeNull());
  await act(async () => {
    expect(first.setGridState(SETTINGS.grid).status).toBe("success");
    expect(first.setColumnLayout(SETTINGS.columns).status).toBe("success");
    first.setSqlDraft("SELECT unfinished WHERE");
  });
  expect(JSON.parse(localStorage.getItem(KEY)!).result_settings).toEqual(SETTINGS);
  initial.unmount();
  const next = _readyViewer();
  const restored = render(
    <FileViewerRecovery
      viewer={next}
      identity={IDENTITY}
      recovery={{ ...recovery, reference: "b".repeat(64) }}
      ready
    />,
  );
  await waitFor(() => expect(next.getSnapshot().queryResult).not.toBeNull());
  expect(vi.mocked(demoApi.fetchRun).mock.calls.at(-1)?.[0]).toMatchObject({ sql: DEFAULT_SQL, state: SETTINGS.grid });
  expect(next.getSnapshot()).toMatchObject({
    sqlDraft: "SELECT unfinished WHERE",
    grid: SETTINGS.grid,
    firstBlockState: SETTINGS.grid,
    columns: SETTINGS.columns,
  });
  await act(async () => next.setGridState({ sorts: [], filters: {} }));
  restored.unmount();
  const third = _readyViewer();
  render(
    <FileViewerRecovery
      viewer={third}
      identity={IDENTITY}
      recovery={{ ...recovery, reference: "c".repeat(64) }}
      ready
    />,
  );
  await waitFor(() => expect(third.getSnapshot().queryResult).not.toBeNull());
  expect(third.getSnapshot().grid).toEqual({ sorts: [], filters: {} });
  expect(third.getSnapshot().columns).toEqual(SETTINGS.columns);
});

it("keeps grid changes made before persistence mounts instead of applying an older checkpoint", async () => {
  vi.mocked(demoApi.fetchRun).mockResolvedValue(queryRunResponseFactory.build({ block: FILTERED_RESULT }));
  const recovery = { reference: REFERENCE, expires_at: Math.floor(Date.now() / 1000) + 600 };
  const viewer = _readyViewer();
  await viewer.loadInitialQuery();
  const currentGrid = { sorts: [], filters: { status: { kind: "values" as const, values: ["active"] } } };
  viewer.setGridState(currentGrid);
  localStorage.setItem(
    KEY,
    JSON.stringify({ sql: "SELECT old", executed_sql: "SELECT old", result_settings: SETTINGS, ...recovery }),
  );
  render(<FileViewerRecovery viewer={viewer} identity={IDENTITY} recovery={recovery} ready />);
  expect(viewer.getSnapshot().grid).toEqual(currentGrid);
  expect(viewer.getSnapshot().sqlDraft).toBe(DEFAULT_SQL);
  expect(JSON.parse(localStorage.getItem(KEY)!).result_settings.grid).toEqual(currentGrid);
  expect(demoApi.fetchRun).toHaveBeenCalledOnce();
});

it("keeps the row and page anchor with the executed query across fresh grants", async () => {
  vi.mocked(demoApi.fetchRun).mockImplementation(async ({ startRow = 0 }) =>
    queryRunResponseFactory.build({
      block: { start_row: startRow, rows: Array.from({ length: 50 }, () => [1]), end_of_result: false },
    }),
  );
  const recovery = { reference: REFERENCE, expires_at: Math.floor(Date.now() / 1000) + 600 };
  const position = { row: 85, column: "id", page: 1 };
  localStorage.setItem(
    KEY,
    JSON.stringify({ sql: "SELECT unfinished WHERE", executed_sql: DEFAULT_SQL, position, ...recovery }),
  );
  const viewer = _readyViewer();
  render(
    <FileViewerRecovery
      viewer={viewer}
      identity={IDENTITY}
      recovery={{ ...recovery, reference: "b".repeat(64) }}
      ready
    />,
  );
  await waitFor(() => expect(viewer.getSnapshot().queryResult).not.toBeNull());
  expect(viewer.getSnapshot().position).toEqual(position);
  expect(viewer.getSnapshot().sqlDraft).toBe("SELECT unfinished WHERE");
  expect(JSON.parse(localStorage.getItem(draftStorageKeys(IDENTITY, "b".repeat(64)).key)!).position).toEqual(position);
});

it("dates file position changes by the reader input even when a layout callback arrives later", async () => {
  const viewer = _readyViewer();
  const recovery = { reference: REFERENCE, expires_at: Math.floor(Date.now() / 1000) + 600 };
  const input = { current: 0 };
  render(<FileViewerRecovery viewer={viewer} identity={IDENTITY} recovery={recovery} ready readerInputAt={input} />);
  await waitFor(() => expect(viewer.getSnapshot().queryResult).not.toBeNull());
  const state = viewer.getSnapshot();
  const observed = (page: number) =>
    viewer.observePosition({ row: 0, column: null, page }, state.gridGeneration, state.queryResult!.resultId);
  const saved = () => JSON.parse(localStorage.getItem(KEY)!);
  const initial = saved().updated_at;
  const clock = vi.spyOn(Date, "now").mockReturnValue(initial + 1000);
  await act(async () => observed(0.25));
  expect(saved().updated_at).toBe(initial);
  input.current = initial + 1500;
  clock.mockReturnValue(initial + 2000);
  await act(async () => observed(0.5));
  expect(saved()).toMatchObject({ position: { page: 0.5 }, updated_at: input.current });
  clock.mockReturnValue(initial + 3000);
  await act(async () => observed(0.75));
  expect(saved().updated_at).toBe(input.current);
});

it("resets row anchors for a new filter or query while retaining the outer page position", async () => {
  vi.mocked(demoApi.fetchRun).mockResolvedValue(queryRunResponseFactory.build({ block: FILTERED_RESULT }));
  const recovery = { reference: REFERENCE, expires_at: Math.floor(Date.now() / 1000) + 600 };
  const viewer = _readyViewer();
  render(<FileViewerRecovery viewer={viewer} identity={IDENTITY} recovery={recovery} ready />);
  await waitFor(() => expect(viewer.getSnapshot().queryResult).not.toBeNull());
  await act(async () => {
    const state = viewer.getSnapshot();
    viewer.observePosition({ row: 85, column: "status", page: 1 }, state.gridGeneration, state.queryResult!.resultId);
    viewer.setGridState(SETTINGS.grid);
  });
  expect(viewer.getSnapshot().position).toEqual({ row: 0, column: "status", page: 1 });
  await act(async () => viewer.runQuery("SELECT id, status FROM data"));
  expect(JSON.parse(localStorage.getItem(KEY)!)).toMatchObject({
    executed_sql: "SELECT id, status FROM data",
    position: { row: 0, column: null, page: 1 },
  });
});

it.each([true, false])("keeps a newer pan ahead of recovery with stored position %s", async (hasPosition) => {
  const response = queryRunResponseFactory.build({ block: FILTERED_RESULT });
  vi.mocked(demoApi.fetchRun).mockResolvedValue(response);
  const recovery = { reference: REFERENCE, expires_at: Math.floor(Date.now() / 1000) + 600 };
  const viewer = _readyViewer();
  await viewer.loadInitialQuery();
  localStorage.setItem(
    KEY,
    JSON.stringify({
      sql: "SELECT old draft",
      executed_sql: "SELECT id, status FROM data",
      position: hasPosition ? { row: 85, column: "status", page: 1 } : undefined,
      ...recovery,
    }),
  );
  let finish!: (result: typeof response) => void;
  vi.mocked(demoApi.fetchRun).mockImplementationOnce(() => new Promise((resolve) => (finish = resolve)));
  render(<FileViewerRecovery viewer={viewer} identity={IDENTITY} recovery={recovery} ready />);
  await act(async () => {
    const state = viewer.getSnapshot();
    viewer.observePosition({ row: 12, column: null, page: 0.5 }, state.gridGeneration, state.queryResult!.resultId);
    finish(response);
  });
  await waitFor(() => expect(viewer.getSnapshot().operation).toBeNull());
  expect(viewer.getSnapshot().queryResult?.sql).toBe(DEFAULT_SQL);
  expect(JSON.parse(localStorage.getItem(KEY)!)).toMatchObject({
    executed_sql: DEFAULT_SQL,
    position: { row: 12, column: null, page: 0.5 },
  });
});

it("ignores viewport callbacks from an earlier result generation", async () => {
  const viewer = _readyViewer();
  await viewer.loadInitialQuery();
  const first = viewer.getSnapshot();
  await viewer.runQuery("SELECT id FROM data");
  viewer.observePosition({ row: 20, column: null, page: 1 }, first.gridGeneration, first.queryResult!.resultId);
  expect(viewer.getSnapshot().position).toBeNull();
});

it.each([
  { name: "negative row", position: { row: -1, column: null, page: 0 } },
  { name: "unbounded row", position: { row: 100_000, column: null, page: 0 } },
  { name: "invalid page", position: { row: 0, column: null, page: 2 } },
])("ignores a $name checkpoint position", ({ position }) => {
  const recovery = { reference: REFERENCE, expires_at: Math.floor(Date.now() / 1000) + 600 };
  localStorage.setItem(KEY, JSON.stringify({ sql: "SELECT old", executed_sql: "SELECT old", position, ...recovery }));
  const viewer = _readyViewer();
  render(<FileViewerRecovery viewer={viewer} identity={IDENTITY} recovery={recovery} ready />);
  expect(viewer.getSnapshot().sqlDraft).toBe(DEFAULT_SQL);
  expect(viewer.getSnapshot().position).toBeNull();
});

it("keeps the visible result and its newer filter when a recovery response arrives late", async () => {
  const response = queryRunResponseFactory.build({ block: FILTERED_RESULT });
  vi.mocked(demoApi.fetchRun).mockResolvedValue(response);
  const recovery = { reference: REFERENCE, expires_at: Math.floor(Date.now() / 1000) + 600 };
  const viewer = _readyViewer();
  await viewer.loadInitialQuery();
  localStorage.setItem(
    KEY,
    JSON.stringify({
      sql: "SELECT unfinished WHERE",
      executed_sql: "SELECT id, status FROM data",
      result_settings: SETTINGS,
      ...recovery,
    }),
  );
  let finish!: (result: typeof response) => void;
  vi.mocked(demoApi.fetchRun).mockImplementationOnce(() => new Promise((resolve) => (finish = resolve)));
  render(<FileViewerRecovery viewer={viewer} identity={IDENTITY} recovery={recovery} ready />);
  const currentGrid = { sorts: [], filters: { status: { kind: "values" as const, values: ["active"] } } };
  await act(async () => {
    viewer.setGridState(currentGrid);
    finish(response);
  });
  await waitFor(() => expect(viewer.getSnapshot().operation).toBeNull());
  expect(viewer.getSnapshot().queryResult?.sql).toBe(DEFAULT_SQL);
  expect(viewer.getSnapshot().grid).toEqual(currentGrid);
  expect(JSON.parse(localStorage.getItem(KEY)!)).toMatchObject({
    executed_sql: DEFAULT_SQL,
    result_settings: { grid: currentGrid },
  });
});

it("preserves edits to the unfinished draft while restoring the query's saved grid", async () => {
  const recovery = { reference: REFERENCE, expires_at: Math.floor(Date.now() / 1000) + 600 };
  localStorage.setItem(
    KEY,
    JSON.stringify({ sql: "SELECT old draft", executed_sql: DEFAULT_SQL, result_settings: SETTINGS, ...recovery }),
  );
  const response = queryRunResponseFactory.build({ block: FILTERED_RESULT });
  let finish!: (result: typeof response) => void;
  vi.mocked(demoApi.fetchRun).mockImplementationOnce(() => new Promise((resolve) => (finish = resolve)));
  const viewer = _readyViewer();
  render(<FileViewerRecovery viewer={viewer} identity={IDENTITY} recovery={recovery} ready />);
  await act(async () => {
    viewer.setSqlDraft("SELECT newer draft WHERE");
    finish(response);
  });
  await waitFor(() => expect(viewer.getSnapshot().queryResult).not.toBeNull());
  expect(viewer.getSnapshot().sqlDraft).toBe("SELECT newer draft WHERE");
  expect(viewer.getSnapshot().grid).toEqual(SETTINGS.grid);
  expect(demoApi.fetchRun).toHaveBeenCalledOnce();
});

it("captures shared bootstrap settings when a legacy checkpoint has SQL but no grid", async () => {
  const recovery = { reference: REFERENCE, expires_at: Math.floor(Date.now() / 1000) + 600 };
  const view = savedViewFactory.build({
    definition: { source: { file_id: "F1" }, sql: DEFAULT_SQL, ...SETTINGS },
  });
  localStorage.setItem(KEY, JSON.stringify({ sql: "SELECT unfinished WHERE", executed_sql: DEFAULT_SQL, ...recovery }));
  const viewer = new ViewerController({
    ...demoApi,
    fetchApply: vi
      .fn()
      .mockResolvedValue({ ...queryRunResponseFactory.build({ block: FILTERED_RESULT }), dataset: null }),
  });
  viewer.bindSource("F1");
  await viewer.initializeView({ source: view.definition.source, view });
  render(<FileViewerRecovery viewer={viewer} identity={IDENTITY} recovery={recovery} ready />);
  expect(JSON.parse(localStorage.getItem(KEY)!).result_settings).toEqual(SETTINGS);
  expect(demoApi.fetchRun).not.toHaveBeenCalled();
});

it.each([
  {
    name: "sort direction",
    settings: { ...SETTINGS, grid: { sorts: [{ column: "id", direction: "sideways" }], filters: {} } },
  },
  { name: "column width", settings: { ...SETTINGS, columns: [{ ...SETTINGS.columns[0], width: -1 }] } },
  { name: "extra fields", settings: { ...SETTINGS, rows: [[1, "private"]] } },
])("ignores a checkpoint with invalid $name settings", ({ settings }) => {
  const recovery = { reference: REFERENCE, expires_at: Math.floor(Date.now() / 1000) + 600 };
  localStorage.setItem(
    KEY,
    JSON.stringify({ sql: "SELECT old", executed_sql: "SELECT old", result_settings: settings, ...recovery }),
  );
  const viewer = _readyViewer();
  render(<FileViewerRecovery viewer={viewer} identity={IDENTITY} recovery={recovery} ready />);
  expect(viewer.getSnapshot().sqlDraft).toBe(DEFAULT_SQL);
  expect(vi.mocked(demoApi.fetchRun).mock.calls.map(([request]) => request.sql)).toEqual([DEFAULT_SQL]);
});

it("retains a successful shared-view query when restoring a legacy draft-only checkpoint", async () => {
  const recovery = { reference: REFERENCE, expires_at: Math.floor(Date.now() / 1000) + 600 };
  localStorage.setItem(KEY, JSON.stringify({ sql: "SELECT unfinished WHERE", ...recovery }));
  const view = savedViewFactory.build({
    definition: { source: { file_id: "F1" }, sql: "SELECT id FROM data LIMIT 1" },
  });
  const viewer = new ViewerController({
    ...demoApi,
    fetchApply: vi.fn().mockResolvedValue({ ...queryRunResponseFactory.build(), dataset: null }),
  });
  viewer.bindSource("F1");
  await viewer.initializeView({ source: view.definition.source, view });
  render(<FileViewerRecovery viewer={viewer} identity={IDENTITY} recovery={recovery} ready />);
  expect(viewer.getSnapshot().sqlDraft).toBe("SELECT unfinished WHERE");
  expect(viewer.getSnapshot().queryResult?.sql).toBe(view.definition.sql);
  expect(JSON.parse(localStorage.getItem(KEY)!).executed_sql).toBe(view.definition.sql);
  expect(demoApi.fetchRun).not.toHaveBeenCalled();
});

it("shows a recovery failure without replacing the saved query with the default", async () => {
  const recovery = { reference: REFERENCE, expires_at: Math.floor(Date.now() / 1000) + 600 };
  localStorage.setItem(
    KEY,
    JSON.stringify({ sql: "SELECT unfinished WHERE", executed_sql: "SELECT id FROM data LIMIT 1", ...recovery }),
  );
  vi.mocked(demoApi.fetchRun).mockRejectedValueOnce(new Error("File is unavailable"));
  const viewer = _readyViewer();
  render(<FileViewerRecovery viewer={viewer} identity={IDENTITY} recovery={recovery} ready />);
  await waitFor(() => expect(viewer.getSnapshot().startupError).toBe("File is unavailable"));
  expect(viewer.getSnapshot().queryResult).toBeNull();
  expect(viewer.getSnapshot().sqlDraft).toBe("SELECT unfinished WHERE");
  expect(JSON.parse(localStorage.getItem(KEY)!).executed_sql).toBe("SELECT id FROM data LIMIT 1");
  expect(demoApi.fetchRun).toHaveBeenCalledOnce();
});

it("does not interrupt a newer Run even when the draft text has not changed", async () => {
  const recovery = { reference: REFERENCE, expires_at: Math.floor(Date.now() / 1000) + 600 };
  localStorage.setItem(
    KEY,
    JSON.stringify({ sql: "SELECT old", executed_sql: "SELECT old", expires_at: recovery.expires_at }),
  );
  let finish!: (response: ReturnType<typeof queryRunResponseFactory.build>) => void;
  vi.mocked(demoApi.fetchRun).mockImplementationOnce(() => new Promise((resolve) => (finish = resolve)));
  const viewer = _readyViewer();
  const pending = viewer.runQuery();
  render(<FileViewerRecovery viewer={viewer} identity={IDENTITY} recovery={recovery} ready />);
  expect(viewer.getSnapshot().sqlDraft).toBe(DEFAULT_SQL);
  await act(async () => {
    finish(queryRunResponseFactory.build());
    await pending;
  });
  expect(viewer.getSnapshot().queryResult?.sql).toBe(DEFAULT_SQL);
  expect(demoApi.fetchRun).toHaveBeenCalledOnce();
});

it("restarts recovery after Strict Mode aborts its first startup request", async () => {
  const recovery = { reference: REFERENCE, expires_at: Math.floor(Date.now() / 1000) + 600 };
  localStorage.setItem(
    KEY,
    JSON.stringify({ sql: "SELECT unfinished WHERE", executed_sql: "SELECT id FROM data LIMIT 1", ...recovery }),
  );
  const viewer = _readyViewer();
  render(
    <StrictMode>
      <RecoveryHost viewer={viewer} recovery={recovery} />
    </StrictMode>,
  );
  await waitFor(() => expect(viewer.getSnapshot().queryResult?.sql).toBe("SELECT id FROM data LIMIT 1"));
  expect(viewer.getSnapshot().sqlDraft).toBe("SELECT unfinished WHERE");
  const requests = vi.mocked(demoApi.fetchRun).mock.calls;
  expect(requests).toHaveLength(2);
  expect(requests.every(([request]) => request.sql === "SELECT id FROM data LIMIT 1")).toBe(true);
  expect(requests[0][1]?.aborted).toBe(true);
});

it.each([
  { name: "non-text", executed_sql: 42 },
  { name: "empty", executed_sql: "" },
  { name: "oversized", executed_sql: "x".repeat(32_769) },
])("ignores a $name executed SQL checkpoint", ({ executed_sql }) => {
  const recovery = { reference: REFERENCE, expires_at: Math.floor(Date.now() / 1000) + 600 };
  localStorage.setItem(KEY, JSON.stringify({ sql: "SELECT old", executed_sql, ...recovery }));
  const viewer = _readyViewer();
  render(<FileViewerRecovery viewer={viewer} identity={IDENTITY} recovery={recovery} ready />);
  expect(viewer.getSnapshot().sqlDraft).toBe(DEFAULT_SQL);
  expect(vi.mocked(demoApi.fetchRun).mock.calls.map(([request]) => request.sql)).toEqual([DEFAULT_SQL]);
});

it("restores across fresh grants without an old lease deleting the newer checkpoint", async () => {
  vi.useFakeTimers();
  vi.setSystemTime(new Date("2026-11-18T12:00:00Z"));
  const now = Math.floor(Date.now() / 1000);
  const first = _readyViewer();
  const oldLease = render(
    <FileViewerRecovery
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
    <FileViewerRecovery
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
    <FileViewerRecovery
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
    <FileViewerRecovery viewer={first} identity={identity} recovery={{ reference: REFERENCE, expires_at }} ready />,
  );
  await act(async () => first.setSqlDraft("SELECT first"));
  ui.unmount();
  const second = _readyViewer();
  render(
    <FileViewerRecovery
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
    <FileViewerRecovery viewer={first} identity={IDENTITY} recovery={{ reference: REFERENCE, expires_at }} ready />,
  );
  await act(async () => first.setSqlDraft("SELECT private_draft"));
  initial.unmount();
  const other = _readyViewer(identity.scope.file_id);
  render(
    <FileViewerRecovery
      viewer={other}
      identity={identity}
      recovery={{ reference: "b".repeat(64), expires_at }}
      ready
    />,
  );
  expect(other.getSnapshot().sqlDraft).toBe(DEFAULT_SQL);
});

it("recovers a JSON object offset across grants independently of the table anchor and draft", async () => {
  const recovery = { reference: REFERENCE, expires_at: Math.floor(Date.now() / 1000) + 600 };
  const first = _readyViewer();
  const ui = render(<FileViewerRecovery viewer={first} identity={IDENTITY} recovery={recovery} ready />);
  await waitFor(() => expect(first.getSnapshot().queryResult).not.toBeNull());
  await act(async () => {
    const state = first.getSnapshot();
    first.observePosition({ row: 12, column: "id", page: 0.6 }, state.gridGeneration, state.queryResult!.resultId);
    first.setResultView("json");
    _reportJson(first, { row: 87, offset: 0.42 });
    first.setSqlDraft("SELECT unfinished WHERE");
  });
  expect(JSON.parse(localStorage.getItem(KEY)!)).toMatchObject({
    json_position: { row: 87, offset: 0.42 },
    position: { row: 12, column: "id", page: 0.6 },
    result_view: "json",
  });
  expect(Object.keys(JSON.parse(localStorage.getItem(KEY)!).json_position).sort()).toEqual(["offset", "row"]);
  ui.unmount();
  const next = _readyViewer();
  render(
    <FileViewerRecovery
      viewer={next}
      identity={IDENTITY}
      recovery={{ ...recovery, reference: "c".repeat(64) }}
      ready
    />,
  );
  await waitFor(() => expect(next.getSnapshot().queryResult).not.toBeNull());
  expect(next.getSnapshot()).toMatchObject({
    jsonPosition: { row: 87, offset: 0.42 },
    resultView: "json",
    sqlDraft: "SELECT unfinished WHERE",
  });
});

it("keeps a JSON pan ahead of a late recovery response", async () => {
  const recovery = { reference: REFERENCE, expires_at: Math.floor(Date.now() / 1000) + 600 };
  const viewer = _readyViewer();
  await viewer.loadInitialQuery();
  await viewer.recoverFileQuery({ resultView: "json" });
  localStorage.setItem(
    KEY,
    JSON.stringify({
      sql: "SELECT old draft",
      executed_sql: "SELECT id FROM data",
      json_position: { row: 80, offset: 0.4 },
      result_view: "json",
      ...recovery,
    }),
  );
  let finish!: (response: ReturnType<typeof queryRunResponseFactory.build>) => void;
  vi.mocked(demoApi.fetchRun).mockImplementationOnce(
    () =>
      new Promise((resolve) => {
        finish = resolve;
      }),
  );
  render(<FileViewerRecovery viewer={viewer} identity={IDENTITY} recovery={recovery} ready />);
  await act(async () => {
    _reportJson(viewer, { row: 15, offset: 0.2 });
    finish(queryRunResponseFactory.build());
  });
  await waitFor(() => expect(viewer.getSnapshot().operation).toBeNull());
  expect(viewer.getSnapshot().queryResult?.sql).toBe(DEFAULT_SQL);
  expect(JSON.parse(localStorage.getItem(KEY)!)).toMatchObject({
    executed_sql: DEFAULT_SQL,
    json_position: { row: 15, offset: 0.2 },
  });
});

it("keeps a JSON choice made before persistence mounts", async () => {
  const recovery = { reference: REFERENCE, expires_at: Math.floor(Date.now() / 1000) + 600 };
  const viewer = _readyViewer();
  await viewer.loadInitialQuery();
  viewer.setResultView("json");
  _reportJson(viewer, { row: 15, offset: 0.2 });
  localStorage.setItem(
    KEY,
    JSON.stringify({
      sql: "SELECT old",
      executed_sql: "SELECT old",
      json_position: { row: 80, offset: 0.4 },
      result_view: "json",
      ...recovery,
    }),
  );
  render(<FileViewerRecovery viewer={viewer} identity={IDENTITY} recovery={recovery} ready />);
  expect(viewer.getSnapshot().jsonPosition).toEqual({ row: 15, offset: 0.2 });
  expect(JSON.parse(localStorage.getItem(KEY)!).json_position).toEqual({ row: 15, offset: 0.2 });
});

it("replaces a failed recovery's pending JSON anchor when the user runs a new query", async () => {
  const recovery = { reference: REFERENCE, expires_at: Math.floor(Date.now() / 1000) + 600 };
  localStorage.setItem(
    KEY,
    JSON.stringify({
      sql: DEFAULT_SQL,
      executed_sql: "SELECT old",
      json_position: { row: 80, offset: 0.4 },
      result_view: "json",
      ...recovery,
    }),
  );
  vi.mocked(demoApi.fetchRun).mockRejectedValueOnce(new Error("File is unavailable"));
  const viewer = _readyViewer();
  render(<FileViewerRecovery viewer={viewer} identity={IDENTITY} recovery={recovery} ready />);
  await waitFor(() => expect(viewer.getSnapshot().startupError).toBe("File is unavailable"));
  expect(JSON.parse(localStorage.getItem(KEY)!).json_position).toEqual({ row: 80, offset: 0.4 });
  await act(async () => viewer.runQuery(DEFAULT_SQL));
  expect(JSON.parse(localStorage.getItem(KEY)!).json_position).toBeNull();
});

it.each([
  { row: -1, offset: 0 },
  { row: 100_000, offset: 0 },
  { row: 2, offset: 1 },
  { row: 2, offset: -0.1 },
  { row: 2, offset: "0.5" },
  { row: 2, offset: 0.5, rows: ["private"] },
])("rejects an invalid JSON checkpoint position %j", (json_position) => {
  const recovery = { reference: REFERENCE, expires_at: Math.floor(Date.now() / 1000) + 600 };
  localStorage.setItem(
    KEY,
    JSON.stringify({ sql: "SELECT old", executed_sql: "SELECT old", json_position, ...recovery }),
  );
  const viewer = _readyViewer();
  render(<FileViewerRecovery viewer={viewer} identity={IDENTITY} recovery={recovery} ready />);
  expect(viewer.getSnapshot().sqlDraft).toBe(DEFAULT_SQL);
  expect(viewer.getSnapshot().jsonPosition).toBeNull();
});

function RecoveryHost({ viewer, recovery }: { viewer: ViewerController; recovery: ViewerRecovery }) {
  useEffect(() => () => viewer.disconnect(), [viewer]);
  return <FileViewerRecovery viewer={viewer} identity={IDENTITY} recovery={recovery} ready />;
}

function _reportJson(viewer: ViewerController, position: JsonPosition) {
  const state = viewer.getSnapshot();
  viewer.observeJsonPosition(position, state.jsonGeneration, state.queryResult!.resultId, state.grid);
}

function _readyViewer(fileId = IDENTITY.scope.file_id): ViewerController {
  const viewer = new ViewerController(demoApi);
  viewer.bindSource(fileId);
  void viewer.initializeView(null);
  return viewer;
}
