import { afterEach, describe, expect, it, vi } from "vitest";
import { createHostedApi } from "./viewerApi";

afterEach(() => vi.unstubAllGlobals());

describe("hosted viewer API", () => {
  it("sends the session bearer on source and SQL requests without putting it in URLs", async () => {
    const requests: Array<{ url: string; headers: HeadersInit | undefined }> = [];
    vi.stubGlobal("fetch", vi.fn(async (url: string, init?: RequestInit) => {
      requests.push({ url, headers: init?.headers });
      if (url.endsWith("/source")) return new Response(JSON.stringify({ filename: "orders.parquet", size_bytes: 15, reader: { format: "parquet" } }));
      if (url.endsWith("/query/json")) return new Response(JSON.stringify({ records: ['{"value":1}'], start_row: 0, end_of_result: true }));
      return new Response(JSON.stringify({ result_id: "a".repeat(32), block: { columns: [], rows: [], start_row: 0, end_of_result: true } }));
    }));
    const api = createHostedApi("private-session");

    expect(await api.fetchSource()).toEqual({ kind: "viewer_file", filename: "orders.parquet", size_bytes: 15, reader: { format: "parquet" } });
    await api.fetchRun("SELECT 1");
    expect((await api.fetchJson({ result_id: "a".repeat(32), start_row: 0, end_row: 25, sorts: [], filters: {} })).records).toEqual(['{"value":1}']);

    expect(requests.map(({ url }) => url)).toEqual(["/api/viewer/source", "/api/viewer/query/run", "/api/viewer/query/json"]);
    for (const request of requests) {
      expect(JSON.stringify(request.headers)).toContain("Bearer private-session");
      expect(request.url).not.toContain("private-session");
    }
  });
});
