import { afterEach, describe, expect, it, vi } from "vitest";
import { createDatabaseStateApi } from "./databaseStateApi";
import type { DatabaseSavedView, DatabaseSavedViewDefinition } from "../database/types";

type Api = ReturnType<typeof createDatabaseStateApi>;
type MutationCase = {
  name: string;
  invoke: (api: Api) => Promise<unknown>;
  path: string;
  body: object;
  response: object;
};

const definition: DatabaseSavedViewDefinition = {
  version: 3,
  source: { kind: "database", resource_id: "warehouse", engine: "postgres" },
  sql: "SELECT * FROM demo.orders",
  grid: { sorts: [], filters: {} },
  columns: [],
  result_view: "table",
};
const privateView: DatabaseSavedView = {
  id: "a".repeat(32),
  kind: "private",
  name: "Orders",
  revision: 2,
  definition,
};
const sharedView: DatabaseSavedView = { ...privateView, id: "b".repeat(32), kind: "shared" };
const operationId = "c".repeat(32);

const mutations: MutationCase[] = [
  {
    name: "create private",
    invoke: (api) => api.saveView({ name: "Orders", definition }),
    path: "views",
    body: { name: "Orders", definition },
    response: privateView,
  },
  {
    name: "update private",
    invoke: (api) =>
      api.saveView({ name: "Orders", definition, view_id: privateView.id, expected_revision: privateView.revision }),
    path: "views",
    body: { name: "Orders", definition, view_id: privateView.id, expected_revision: 2 },
    response: privateView,
  },
  {
    name: "update shared",
    invoke: (api) =>
      api.updateShared({ name: "Orders", definition, view_id: sharedView.id, expected_revision: sharedView.revision }),
    path: "shared-views/update",
    body: { name: "Orders", definition, view_id: sharedView.id, expected_revision: 2 },
    response: sharedView,
  },
  {
    name: "share private",
    invoke: (api) =>
      api.shareView({
        name: "Orders",
        private_view_id: privateView.id,
        expected_revision: privateView.revision,
        operation_id: operationId,
      }),
    path: "views/share",
    body: { name: "Orders", private_view_id: privateView.id, expected_revision: 2, operation_id: operationId },
    response: sharedView,
  },
  {
    name: "copy shared",
    invoke: (api) => api.copyToPrivate({ shared_view_id: sharedView.id, expected_revision: sharedView.revision }),
    path: "shared-views/copy-private",
    body: { shared_view_id: sharedView.id, expected_revision: 2 },
    response: privateView,
  },
  {
    name: "delete private",
    invoke: (api) => api.deleteView({ view_id: privateView.id, expected_revision: privateView.revision }),
    path: "views/delete",
    body: { view_id: privateView.id, expected_revision: 2 },
    response: { id: privateView.id },
  },
  {
    name: "delete shared",
    invoke: (api) => api.deleteShared({ view_id: sharedView.id, expected_revision: sharedView.revision }),
    path: "shared-views/delete",
    body: { view_id: sharedView.id, expected_revision: 2 },
    response: { id: sharedView.id },
  },
];

afterEach(() => vi.unstubAllGlobals());

describe("database saved-view HTTP contract", () => {
  it.each(mutations)("preserves the $name payload and response", async ({ invoke, path, body, response }) => {
    const fetcher = vi.fn<(url: string, init?: RequestInit) => Promise<Response>>(
      async () => new Response(JSON.stringify(response)),
    );
    vi.stubGlobal("fetch", fetcher);
    expect(await invoke(createDatabaseStateApi("token", "warehouse"))).toEqual(response);
    const [url, init] = fetcher.mock.calls[0];
    expect(fetcher).toHaveBeenCalledOnce();
    expect(url).toBe(`/api/viewer/database/warehouse/${path}`);
    expect(init?.method).toBe("POST");
    expect(JSON.parse(String(init?.body))).toEqual(body);
    expect(new Headers(init?.headers).get("Authorization")).toBe("Bearer token");
    expect(new Headers(init?.headers).get("Content-Type")).toBe("application/json");
  });

  it("forwards cancellation to state and shared-view reads", async () => {
    const fetcher = vi.fn<(url: string, init?: RequestInit) => Promise<Response>>(async () => new Response("{}"));
    vi.stubGlobal("fetch", fetcher);
    const api = createDatabaseStateApi("token", "warehouse");
    const controller = new AbortController();
    await api.load(controller.signal);
    await api.getShared(sharedView.id, controller.signal);
    expect(fetcher.mock.calls.map(([url]) => url)).toEqual([
      "/api/viewer/database/warehouse/state",
      `/api/viewer/database/warehouse/shared-views/${sharedView.id}`,
    ]);
    for (const [, init] of fetcher.mock.calls) {
      expect(init?.signal).toBe(controller.signal);
      expect(new Headers(init?.headers).get("Authorization")).toBe("Bearer token");
    }
  });
});
