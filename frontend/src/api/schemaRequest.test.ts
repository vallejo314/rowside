import { afterEach, expect, it, vi } from "vitest";
import { demoApi } from "./demoApi";
import { createHostedApi } from "./hostedApi";

afterEach(() => vi.unstubAllGlobals());

it.each([
  { name: "demo", api: demoApi, prefix: "/api/example", authorization: null },
  { name: "hosted", api: createHostedApi("token"), prefix: "/api/viewer", authorization: "Bearer token" },
])("scopes $name schema reads to the selected dataset", async ({ api, prefix, authorization }) => {
  const schema = { columns: [{ name: "Order ID", data_type: "INTEGER" }] };
  const fetcher = vi.fn<typeof fetch>(async () => Response.json(schema));
  vi.stubGlobal("fetch", fetcher);
  const controller = new AbortController();

  for (const datasetId of [undefined, "", "sheet /&?=1"]) {
    expect(await api.fetchSchema({ datasetId }, controller.signal)).toEqual(schema);
    const [url, init] = fetcher.mock.calls.at(-1)!;
    expect(url).toBe(`${prefix}/schema${datasetId ? "?dataset_id=sheet%20%2F%26%3F%3D1" : ""}`);
    expect(init?.signal).toBe(controller.signal);
    expect(new Headers(init?.headers).get("Authorization")).toBe(authorization);
  }
});
