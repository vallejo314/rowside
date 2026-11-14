// @vitest-environment jsdom
import { act } from "react";
import { cleanup, renderHook, waitFor } from "@testing-library/react";
import { afterEach, beforeEach, expect, it, vi } from "vitest";
import { createDatabaseApi, fetchDatabaseResources } from "../api/databaseApi";
import { createDatabaseStateApi, fetchDatabaseLaunch } from "../api/databaseStateApi";
import type { DatabaseSavedView, DatabaseLaunch } from "../database/types";
import { queryRunResponseFactory } from "../api/testFactories";
import { useDatabaseReaderSession } from "./useDatabaseReaderSession";

vi.mock("../api/databaseApi");
vi.mock("../api/databaseStateApi");

const privateView: DatabaseSavedView = {
  id: "a".repeat(32),
  kind: "private",
  name: "Orders",
  revision: 1,
  definition: {
    version: 3,
    source: { kind: "database", resource_id: "warehouse", engine: "postgres" },
    sql: "SELECT id FROM orders",
    grid: { sorts: [], filters: {} },
    columns: [],
    result_view: "table",
  },
};
const sharedView: DatabaseSavedView = { ...privateView, id: "b".repeat(32), kind: "shared" };

beforeEach(() => {
  vi.resetAllMocks();
  vi.stubGlobal("IS_REACT_ACT_ENVIRONMENT", true);
});
afterEach(() => {
  cleanup();
  vi.unstubAllGlobals();
});

it("cancels a shared lookup on unmount before it can start a database query", async () => {
  const { query, metadata } = _apis();
  const lookup = _deferred<{ source: DatabaseSavedView["definition"]["source"]; view: DatabaseSavedView }>();
  metadata.getShared.mockReturnValueOnce(lookup.promise);
  const ui = await _mount();
  let opening!: Promise<boolean>;
  await act(async () => {
    opening = ui.result.current.openSaved(sharedView);
  });
  const signal = metadata.getShared.mock.calls[0][1];
  ui.unmount();
  await act(async () => {
    lookup.resolve({ source: sharedView.definition.source, view: sharedView });
    await opening;
  });
  expect(query.fetchRun).not.toHaveBeenCalled();
  expect(signal?.aborted).toBe(true);
});

it.each([privateView, sharedView])("deletes the $kind view using its current revision", async (view) => {
  const { metadata } = _apis();
  const ui = await _mount();
  await act(async () => ui.result.current.openSaved(view, true));
  await act(async () => ui.result.current.deleteView());
  const expected = view.kind === "shared" ? metadata.deleteShared : metadata.deleteView;
  const other = view.kind === "shared" ? metadata.deleteView : metadata.deleteShared;
  expect(expected).toHaveBeenCalledExactlyOnceWith({ view_id: view.id, expected_revision: view.revision });
  expect(other).not.toHaveBeenCalled();
  expect(ui.result.current.session.activeView).toBeNull();
});

it.each(["save", "update", "share", "copy", "delete"] as const)(
  "does not reload metadata after an unmounted %s completes",
  async (operation) => {
    const { metadata } = _apis();
    const ui = await _mount();
    await act(async () =>
      ui.result.current.openSaved(operation === "copy" || operation === "update" ? sharedView : privateView, true),
    );
    const response = _deferred<DatabaseSavedView>();
    const deletion = _deferred<{ id: string }>();
    if (operation === "delete") metadata.deleteView.mockReturnValueOnce(deletion.promise);
    else if (operation === "update") metadata.updateShared.mockReturnValueOnce(response.promise);
    else
      metadata[
        operation === "save" ? "saveView" : operation === "share" ? "shareView" : "copyToPrivate"
      ].mockReturnValueOnce(response.promise);
    let pending!: Promise<void>;
    await act(async () => {
      pending =
        operation === "save" || operation === "update"
          ? ui.result.current.saveView()
          : operation === "share"
            ? ui.result.current.shareView()
            : operation === "copy"
              ? ui.result.current.copyView()
              : ui.result.current.deleteView();
    });
    ui.unmount();
    await act(async () => {
      if (operation === "delete") deletion.resolve({ id: privateView.id });
      else response.resolve(operation === "share" ? sharedView : privateView);
      await pending;
    });
    expect(metadata.load).toHaveBeenCalledOnce();
  },
);

it.each(["save", "update", "share", "copy", "delete"] as const)(
  "retains a committed %s when the list refresh fails and can retry the list",
  async (operation) => {
    const { metadata } = _apis();
    const ui = await _mount();
    const initial = operation === "copy" || operation === "update" ? sharedView : privateView;
    await act(async () => ui.result.current.openSaved(initial, true));
    const saved = { ...initial, name: "Changed", revision: 2, reply_warning: "Reply could not be refreshed." };
    const copied = { ...privateView, id: "c".repeat(32) };
    metadata.saveView.mockResolvedValueOnce(saved);
    metadata.updateShared.mockResolvedValueOnce(saved);
    metadata.shareView.mockResolvedValueOnce(sharedView);
    metadata.copyToPrivate.mockResolvedValueOnce(copied);
    metadata.load.mockRejectedValueOnce(new Error("List unavailable"));
    await act(async () => {
      if (operation === "save" || operation === "update") await ui.result.current.saveView();
      else if (operation === "share") await ui.result.current.shareView();
      else if (operation === "copy") await ui.result.current.copyView();
      else await ui.result.current.deleteView();
    });
    const expected =
      operation === "save" || operation === "update" ? saved : operation === "share" ? sharedView : copied;
    expect(ui.result.current.session.activeView).toEqual(operation === "delete" ? null : expected);
    if (operation === "delete") expect(ui.result.current.session.views).not.toContainEqual(privateView);
    else expect(ui.result.current.session.views).toContainEqual(expected);
    expect(ui.result.current.session.notice).toBe(
      operation === "save" || operation === "update" ? saved.reply_warning : null,
    );
    expect(ui.result.current.session.viewsError).toBe("List unavailable");
    metadata.load.mockResolvedValueOnce({ views: [], initial_view: null });
    await act(async () => ui.result.current.retryViews());
    await waitFor(() => expect(ui.result.current.session.viewsError).toBeNull());
    expect(metadata.load).toHaveBeenCalledTimes(3);
  },
);

it("reloads private revisions after a failed write so the latest view can be reopened", async () => {
  const { metadata } = _apis();
  const ui = await _mount();
  await act(async () => ui.result.current.openSaved(privateView, true));
  const newer = { ...privateView, revision: 2 };
  metadata.saveView.mockRejectedValueOnce(new Error("Saved view changed; reload before saving again"));
  metadata.load.mockResolvedValueOnce({ views: [newer], initial_view: null });
  await act(async () => ui.result.current.saveView());
  expect(ui.result.current.session.views).toEqual([newer]);
  expect(ui.result.current.session.notice).toContain("Saved view changed");
  await act(async () => ui.result.current.openSaved(ui.result.current.session.views![0]));
  await act(async () => ui.result.current.saveView());
  expect(metadata.saveView.mock.lastCall?.[0].expected_revision).toBe(2);
});

it.each([false, true])("restores a newer confirmed share before selecting it (retry=%s)", async (retry) => {
  const { query, metadata } = _apis();
  const ui = await _mount();
  await act(async () => ui.result.current.openSaved(privateView, true));
  const newer: DatabaseSavedView = {
    ...sharedView,
    revision: 3,
    definition: { ...sharedView.definition, sql: "SELECT id FROM orders LIMIT 1", result_view: "json" },
  };
  metadata.shareView.mockResolvedValue(newer);
  if (retry) {
    query.fetchRun.mockRejectedValueOnce(new Error("Query unavailable"));
    await act(async () => ui.result.current.shareView());
    expect(ui.result.current.session.activeView).toEqual(privateView);
    expect(ui.result.current.session.notice).toContain("Query unavailable");
  }
  await act(async () => ui.result.current.shareView());
  expect(ui.result.current.session.activeView).toEqual(newer);
  expect(ui.result.current.session.result?.sql).toBe(newer.definition.sql);
  expect(ui.result.current.session.draft).toBe(newer.definition.sql);
  expect(ui.result.current.session.resultView).toBe("json");
  if (retry)
    expect(metadata.shareView.mock.calls[0][0].operation_id).toBe(metadata.shareView.mock.calls[1][0].operation_id);
});

it("retains a confirmed shared revision when both restoration and list refresh fail", async () => {
  const { query, metadata } = _apis();
  const ui = await _mount();
  await act(async () => ui.result.current.openSaved(privateView, true));
  const confirmed: DatabaseSavedView = {
    ...sharedView,
    revision: 4,
    definition: { ...sharedView.definition, sql: "SELECT id FROM orders LIMIT 2" },
  };
  metadata.shareView.mockResolvedValueOnce(confirmed);
  query.fetchRun.mockRejectedValueOnce(new Error("Query unavailable"));
  metadata.load.mockRejectedValueOnce(new Error("List unavailable"));
  await act(async () => ui.result.current.shareView());
  expect(ui.result.current.session.activeView).toEqual(privateView);
  expect(ui.result.current.session.result?.sql).toBe(privateView.definition.sql);
  expect(ui.result.current.session.notice).toBe("Query unavailable");
  expect(ui.result.current.session.viewsError).toBe("List unavailable");
  expect(ui.result.current.session.views).toContainEqual(confirmed);
});

it("keeps confirmed records visible while retrying a failed list refresh", async () => {
  const { metadata } = _apis();
  const ui = await _mount();
  await act(async () => ui.result.current.openSaved(privateView, true));
  const saved = { ...privateView, revision: 2 };
  metadata.saveView.mockResolvedValueOnce(saved);
  metadata.load.mockRejectedValueOnce(new Error("List unavailable"));
  await act(async () => ui.result.current.saveView());
  const reload = _deferred<{ views: DatabaseSavedView[]; initial_view: null }>();
  metadata.load.mockReturnValueOnce(reload.promise);
  await act(async () => ui.result.current.retryViews());
  expect(ui.result.current.session.views).toContainEqual(saved);
  await act(async () => reload.resolve({ views: [saved], initial_view: null }));
  expect(ui.result.current.session.views).toEqual([saved]);
});

it("admits only one foreground operation before React renders its busy state", async () => {
  const { metadata, query } = _apis();
  const ui = await _mount();
  await act(async () => ui.result.current.openSaved(privateView, true));
  const write = _deferred<DatabaseSavedView>();
  metadata.saveView.mockReturnValueOnce(write.promise);
  let first!: Promise<void>;
  await act(async () => {
    first = ui.result.current.saveView();
    await ui.result.current.saveView();
    await ui.result.current.runQuery("SELECT 9");
  });
  expect(metadata.saveView).toHaveBeenCalledOnce();
  expect(query.fetchRun).toHaveBeenCalledOnce();
  expect(ui.result.current.controlsBusy).toBe(true);
  await act(async () => {
    write.resolve(privateView);
    await first;
  });
  expect(ui.result.current.controlsBusy).toBe(false);
});

it("keeps a late initial list response from replacing a confirmed write", async () => {
  const { metadata } = _apis();
  const initial = _deferred<{ views: DatabaseSavedView[]; initial_view: null }>();
  const saved = { ...privateView, revision: 2 };
  metadata.load.mockReturnValueOnce(initial.promise).mockResolvedValueOnce({ views: [saved], initial_view: null });
  metadata.saveView.mockResolvedValueOnce(saved);
  const ui = renderHook(() => useDatabaseReaderSession("session-token"));
  await waitFor(() => expect(ui.result.current.resources).not.toBeNull());
  await act(async () => ui.result.current.selectResource("warehouse"));
  await waitFor(() => expect(metadata.load).toHaveBeenCalledOnce());
  const signal = metadata.load.mock.calls[0][0];
  await act(async () => ui.result.current.runQuery("SELECT id FROM orders"));
  await act(async () => ui.result.current.setViewName("Orders"));
  await act(async () => ui.result.current.saveView());
  await act(async () => initial.resolve({ views: [], initial_view: null }));
  expect(signal?.aborted).toBe(true);
  expect(ui.result.current.session.views).toEqual([saved]);
});

it("shares an equivalent legacy PostgreSQL definition without rerunning or changing its draft", async () => {
  const { query } = _apis();
  const ui = await _mount();
  const legacy: DatabaseSavedView = {
    ...privateView,
    definition: { ...privateView.definition, version: 2, source: { kind: "database", resource_id: "warehouse" } },
  };
  const before = structuredClone(legacy);
  await act(async () => ui.result.current.openSaved(legacy, true));
  await act(async () => ui.result.current.setDraft("SELECT unfinished"));
  await act(async () => ui.result.current.shareView());
  expect(query.fetchRun).toHaveBeenCalledOnce();
  expect(ui.result.current.session.draft).toBe("SELECT unfinished");
  expect(ui.result.current.session.activeView).toEqual(sharedView);
  expect(legacy).toEqual(before);
});

it.each(["warehouse", "other"])(
  "keeps a manual %s selection when shared launch metadata arrives late",
  async (selected) => {
    const { query } = _apis();
    vi.mocked(fetchDatabaseResources).mockResolvedValue([
      { id: "warehouse", label: "Warehouse", kind: "postgres" },
      { id: "other", label: "Other", kind: "postgres" },
    ]);
    const pending = _deferred<DatabaseLaunch>();
    vi.mocked(fetchDatabaseLaunch).mockReturnValueOnce(pending.promise);
    const ui = renderHook(() => useDatabaseReaderSession("session-token"));
    await waitFor(() => expect(ui.result.current.resources).not.toBeNull());
    await act(async () => ui.result.current.selectResource(selected));
    await act(async () => ui.result.current.setDraft("SELECT manual_work"));
    await act(async () => pending.resolve(_sharedLaunch()));
    expect(ui.result.current.selectedId).toBe(selected);
    expect(ui.result.current.session.draft).toBe("SELECT manual_work");
    expect(ui.result.current.pendingView).toBeNull();
    expect(query.fetchRun).not.toHaveBeenCalled();
  },
);

it.each(["launch-first", "resources-first"])(
  "reports an unavailable launch resource regardless of response order: %s",
  async (order) => {
    const { query, metadata } = _apis();
    const launch = _deferred<DatabaseLaunch>();
    const resources = _deferred<Awaited<ReturnType<typeof fetchDatabaseResources>>>();
    vi.mocked(fetchDatabaseLaunch).mockReturnValueOnce(launch.promise);
    vi.mocked(fetchDatabaseResources).mockReturnValueOnce(resources.promise);
    const ui = renderHook(() => useDatabaseReaderSession("session-token"));
    if (order === "launch-first") {
      await act(async () => launch.resolve(_sharedLaunch()));
      expect(metadata.load).not.toHaveBeenCalled();
      await act(async () => resources.resolve([]));
    } else {
      await act(async () => resources.resolve([]));
      await act(async () => launch.resolve(_sharedLaunch()));
    }
    expect(ui.result.current.selectedId).toBe("");
    expect(ui.result.current.launchError).toContain("unavailable");
    expect(query.fetchRun).not.toHaveBeenCalled();
    expect(query.fetchCatalog).not.toHaveBeenCalled();
    expect(metadata.load).not.toHaveBeenCalled();
  },
);

it("retries launch metadata without taking over an existing manual selection", async () => {
  const { query } = _apis();
  vi.mocked(fetchDatabaseLaunch).mockRejectedValueOnce(new Error("Launch unavailable"));
  const ui = await _mount();
  await act(async () => ui.result.current.setDraft("SELECT manual_work"));
  expect(ui.result.current.launchError).toBe("Launch unavailable");
  vi.mocked(fetchDatabaseLaunch).mockResolvedValueOnce(_sharedLaunch());
  await act(async () => ui.result.current.retryLaunch());
  await waitFor(() => expect(ui.result.current.launchError).toBeNull());
  expect(fetchDatabaseLaunch).toHaveBeenCalledTimes(2);
  expect(ui.result.current.session.draft).toBe("SELECT manual_work");
  expect(query.fetchRun).not.toHaveBeenCalled();
});

it("retries an initial shared query using refreshed launch metadata", async () => {
  const { query } = _apis();
  vi.mocked(fetchDatabaseLaunch).mockResolvedValueOnce(_sharedLaunch());
  query.fetchRun.mockRejectedValueOnce(new Error("Database unavailable"));
  const ui = renderHook(() => useDatabaseReaderSession("session-token"));
  await waitFor(() => expect(ui.result.current.session.notice).toContain("Database unavailable"));
  expect(ui.result.current.initialViewFailed).toBe(true);
  const newer = { ...sharedView, revision: 2, definition: { ...sharedView.definition, sql: "SELECT 2" } };
  vi.mocked(fetchDatabaseLaunch).mockResolvedValueOnce({
    ..._sharedLaunch(),
    initial_view: { source: newer.definition.source, view: newer },
  });
  await act(async () => ui.result.current.retryLaunch());
  await waitFor(() => expect(ui.result.current.session.activeView).toEqual(newer));
  expect(query.fetchRun).toHaveBeenLastCalledWith(
    { sql: "SELECT 2", state: newer.definition.grid },
    expect.any(AbortSignal),
  );
  expect(ui.result.current.initialViewFailed).toBe(false);
  expect(ui.result.current.pendingView).toBeNull();
});

it("waits for the resource list before opening the initial saved view", async () => {
  const { query, metadata } = _apis();
  const resources = _deferred<Awaited<ReturnType<typeof fetchDatabaseResources>>>();
  vi.mocked(fetchDatabaseResources).mockReturnValueOnce(resources.promise);
  vi.mocked(fetchDatabaseLaunch).mockResolvedValueOnce(_sharedLaunch());
  const ui = renderHook(() => useDatabaseReaderSession("session-token"));
  await waitFor(() => expect(ui.result.current.launch).not.toBeNull());
  expect(query.fetchRun).not.toHaveBeenCalled();
  expect(metadata.load).not.toHaveBeenCalled();
  await act(async () => resources.resolve([{ id: "warehouse", label: "Warehouse", kind: "postgres" }]));
  await waitFor(() => expect(ui.result.current.session.activeView).toEqual(sharedView));
  expect(query.fetchRun).toHaveBeenCalledOnce();
});

it("refreshes source availability when retrying an unavailable shared launch", async () => {
  const { query } = _apis();
  vi.mocked(fetchDatabaseResources).mockResolvedValueOnce([]);
  vi.mocked(fetchDatabaseLaunch).mockResolvedValue(_sharedLaunch());
  const ui = renderHook(() => useDatabaseReaderSession("session-token"));
  await waitFor(() => expect(ui.result.current.launchError).toContain("unavailable"));
  await act(async () => ui.result.current.retryLaunch());
  await waitFor(() => expect(ui.result.current.session.activeView).toEqual(sharedView));
  expect(fetchDatabaseResources).toHaveBeenCalledTimes(2);
  expect(query.fetchRun).toHaveBeenCalledOnce();
});

it("waits for refreshed source grants before retrying an initial query", async () => {
  const { query } = _apis();
  vi.mocked(fetchDatabaseLaunch).mockResolvedValue(_sharedLaunch());
  query.fetchRun.mockRejectedValueOnce(new Error("Database unavailable"));
  const ui = renderHook(() => useDatabaseReaderSession("session-token"));
  await waitFor(() => expect(ui.result.current.initialViewFailed).toBe(true));
  const resources = _deferred<Awaited<ReturnType<typeof fetchDatabaseResources>>>();
  vi.mocked(fetchDatabaseResources).mockReturnValueOnce(resources.promise);
  vi.mocked(fetchDatabaseLaunch).mockResolvedValueOnce(_sharedLaunch());
  await act(async () => ui.result.current.retryLaunch());
  expect(fetchDatabaseLaunch).toHaveBeenCalledTimes(2);
  expect(query.fetchRun).toHaveBeenCalledOnce();
  await act(async () => resources.resolve([]));
  expect(ui.result.current.launchError).toContain("unavailable");
  expect(ui.result.current.selectedId).toBe("");
  expect(query.fetchRun).toHaveBeenCalledOnce();
});

it("keeps an initial-view retry busy while launch metadata is pending", async () => {
  const { query } = _apis();
  vi.mocked(fetchDatabaseLaunch).mockResolvedValueOnce(_sharedLaunch());
  query.fetchRun.mockRejectedValueOnce(new Error("Initial query failed"));
  const ui = renderHook(() => useDatabaseReaderSession("session-token"));
  await waitFor(() => expect(ui.result.current.initialViewFailed).toBe(true));
  const launch = _deferred<DatabaseLaunch>();
  vi.mocked(fetchDatabaseLaunch).mockReturnValueOnce(launch.promise);
  await act(async () => ui.result.current.retryLaunch());
  expect(ui.result.current.controlsBusy).toBe(true);
  expect(ui.result.current.pendingView?.name).toBe(sharedView.name);
  await act(async () => ui.result.current.runQuery("SELECT manual_query"));
  expect(query.fetchRun).toHaveBeenCalledOnce();
  await act(async () => launch.resolve(_sharedLaunch()));
  await waitFor(() => expect(ui.result.current.session.activeView).toEqual(sharedView));
  expect(ui.result.current.controlsBusy).toBe(false);
});

it.each(["run", "draft", "catalog", "open"])(
  "retires automatic launch recovery after manual %s work",
  async (action) => {
    const { query } = _apis();
    vi.mocked(fetchDatabaseLaunch).mockResolvedValueOnce(_sharedLaunch());
    query.fetchRun.mockRejectedValueOnce(new Error("Initial query failed"));
    const ui = renderHook(() => useDatabaseReaderSession("session-token"));
    await waitFor(() => expect(ui.result.current.initialViewFailed).toBe(true));
    await act(async () => {
      if (action === "run") await ui.result.current.runQuery("SELECT manual_query");
      else if (action === "draft") ui.result.current.setDraft("SELECT manual_draft");
      else if (action === "catalog") ui.result.current.chooseCatalogQuery({ schema: "public", relation: "orders" });
      else await ui.result.current.openSaved(privateView);
    });
    expect(ui.result.current.initialViewFailed).toBe(false);
    const before = ui.result.current.session;
    const runs = query.fetchRun.mock.calls.length;
    vi.mocked(fetchDatabaseLaunch).mockResolvedValueOnce(_sharedLaunch());
    await act(async () => ui.result.current.retryLaunch());
    await waitFor(() => expect(ui.result.current.launchLoading).toBe(false));
    expect(query.fetchRun).toHaveBeenCalledTimes(runs);
    expect(ui.result.current.session.draft).toBe(before.draft);
    expect(ui.result.current.session.result).toEqual(before.result);
    expect(ui.result.current.session.activeView).toEqual(before.activeView);
  },
);

it("keeps initial recovery available when the editor repeats its current draft", async () => {
  const { query } = _apis();
  vi.mocked(fetchDatabaseLaunch).mockResolvedValueOnce(_sharedLaunch());
  query.fetchRun.mockRejectedValueOnce(new Error("Initial query failed"));
  const ui = renderHook(() => useDatabaseReaderSession("session-token"));
  await waitFor(() => expect(ui.result.current.initialViewFailed).toBe(true));
  await act(async () => ui.result.current.setDraft(ui.result.current.session.draft));
  expect(ui.result.current.initialViewFailed).toBe(true);
});

async function _mount() {
  const ui = renderHook(() => useDatabaseReaderSession("session-token"));
  await waitFor(() => expect(ui.result.current.resources).not.toBeNull());
  await act(async () => ui.result.current.selectResource("warehouse"));
  await waitFor(() => expect(ui.result.current.session.views).not.toBeNull());
  return ui;
}

function _apis() {
  const result = queryRunResponseFactory.build();
  const query = {
    fetchCatalog: vi.fn(async () => ({ database_name: "warehouse", columns: [] })),
    fetchRun: vi.fn<ReturnType<typeof createDatabaseApi>["fetchRun"]>(async () => result),
    fetchRows: vi.fn(async () => result.block),
    fetchValues: vi.fn(),
    fetchJson: vi.fn(),
    fetchExport: vi.fn(),
  };
  const metadata = {
    load: vi.fn<ReturnType<typeof createDatabaseStateApi>["load"]>(async () => ({
      views: [privateView, sharedView],
      initial_view: null,
    })),
    getShared: vi.fn<ReturnType<typeof createDatabaseStateApi>["getShared"]>(async () => ({
      source: sharedView.definition.source,
      view: sharedView,
    })),
    saveView: vi.fn<ReturnType<typeof createDatabaseStateApi>["saveView"]>().mockResolvedValue(privateView),
    updateShared: vi.fn<ReturnType<typeof createDatabaseStateApi>["updateShared"]>().mockResolvedValue(sharedView),
    shareView: vi.fn<ReturnType<typeof createDatabaseStateApi>["shareView"]>().mockResolvedValue(sharedView),
    copyToPrivate: vi.fn<ReturnType<typeof createDatabaseStateApi>["copyToPrivate"]>().mockResolvedValue(privateView),
    deleteView: vi
      .fn<ReturnType<typeof createDatabaseStateApi>["deleteView"]>()
      .mockResolvedValue({ id: privateView.id }),
    deleteShared: vi
      .fn<ReturnType<typeof createDatabaseStateApi>["deleteShared"]>()
      .mockResolvedValue({ id: sharedView.id }),
  };
  vi.mocked(createDatabaseApi).mockReturnValue(query);
  vi.mocked(createDatabaseStateApi).mockReturnValue(metadata);
  vi.mocked(fetchDatabaseResources).mockResolvedValue([{ id: "warehouse", label: "Warehouse", kind: "postgres" }]);
  vi.mocked(fetchDatabaseLaunch).mockResolvedValue({
    resource_id: null,
    initial_view: null,
    launch: { thread: { channel_id: "C1", thread_ts: "123.456" }, shared_view_id: null },
  });
  return { query, metadata };
}

function _sharedLaunch(): DatabaseLaunch {
  return {
    resource_id: "warehouse",
    initial_view: { source: sharedView.definition.source, view: sharedView },
    launch: { thread: { channel_id: "C1", thread_ts: "123.456" }, shared_view_id: sharedView.id },
  };
}

function _deferred<T>() {
  let resolve!: (value: T) => void;
  const promise = new Promise<T>((complete) => {
    resolve = complete;
  });
  return { promise, resolve };
}
