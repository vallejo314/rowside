import { afterEach, expect, it, vi } from "vitest";
import { createHostedApi } from "./hostedApi";
import { createDatabaseApi } from "./databaseApi";
import { fetchQueryValues } from "./demoApi";

afterEach(() => vi.unstubAllGlobals());

it.each(["demo", "hosted", "database"])(
  "forwards the %s value lookup signal without changing its scope",
  async (kind) => {
    const fetcher = vi.fn<typeof fetch>(async () => Response.json({ kind: "values", values: ["A"] }));
    vi.stubGlobal("fetch", fetcher);
    const read =
      kind === "demo"
        ? fetchQueryValues
        : kind === "hosted"
          ? createHostedApi("token").fetchValues
          : createDatabaseApi("token", "warehouse").fetchValues;
    const controller = new AbortController();
    expect(await read({ resultId: "result-a", column: "status" }, controller.signal)).toEqual({
      kind: "values",
      values: ["A"],
    });
    const [url, init] = fetcher.mock.calls[0];
    expect(url).toBe(
      kind === "demo"
        ? "/api/example/query/values"
        : kind === "hosted"
          ? "/api/viewer/query/values"
          : "/api/viewer/database/query/values",
    );
    expect(init?.signal).toBe(controller.signal);
    expect(JSON.parse(String(init?.body))).toEqual({
      result_id: "result-a",
      column: "status",
      ...(kind === "database" ? { resource_id: "warehouse" } : {}),
    });
    expect(new Headers(init?.headers).get("Authorization")).toBe(kind === "demo" ? null : "Bearer token");
    controller.abort();
    expect(init?.signal?.aborted).toBe(true);
  },
);
