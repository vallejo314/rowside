import { afterEach, expect, it, vi } from "vitest";
import { demoApi } from "./demoApi";
import { createHostedApi } from "./hostedApi";
import { createDatabaseApi } from "./databaseApi";
import type { ExportFormat, ResultViewState } from "./types";

afterEach(() => vi.unstubAllGlobals());

it.each(["demo", "hosted", "database"])("preserves the %s export request and cancellation signal", async (kind) => {
  const link = { download_path: "/api/example/query/download/csv/ticket", expires_in_seconds: 120 };
  const fetcher = vi.fn<typeof fetch>(async () => Response.json(link));
  vi.stubGlobal("fetch", fetcher);
  const api =
    kind === "demo" ? demoApi : kind === "hosted" ? createHostedApi("token") : createDatabaseApi("token", "warehouse");
  const prefix = kind === "demo" ? "/api/example" : kind === "hosted" ? "/api/viewer" : "/api/viewer/database";
  const state: ResultViewState = {
    sorts: [{ column: "Total", direction: "desc" }],
    filters: { Status: { kind: "values", values: ["Open", null] } },
  };
  const controller = new AbortController();

  for (const format of ["csv", "parquet", "xlsx"] satisfies ExportFormat[]) {
    expect(await api.fetchExport({ format, resultId: "result-a", state }, controller.signal)).toEqual(link);
    const [url, init] = fetcher.mock.calls.at(-1)!;
    expect(url).toBe(`${prefix}/query/export/${format}`);
    expect(init?.method).toBe("POST");
    expect(init?.signal).toBe(controller.signal);
    expect(new Headers(init?.headers).get("Authorization")).toBe(kind === "demo" ? null : "Bearer token");
    expect(JSON.parse(String(init?.body))).toEqual({
      result_id: "result-a",
      ...state,
      ...(kind === "database" ? { resource_id: "warehouse" } : {}),
    });
  }
});
