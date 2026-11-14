import { afterEach, describe, expect, it, vi } from "vitest";
import { createHostedApi } from "./hostedApi";

afterEach(() => vi.unstubAllGlobals());

describe("hosted viewer API", () => {
  it("sends the session bearer on source and SQL requests without putting it in URLs", async () => {
    const requests: Array<{ url: string; headers: HeadersInit | undefined; body: BodyInit | null | undefined }> = [];
    vi.stubGlobal(
      "fetch",
      vi.fn(async (url: string, init?: RequestInit) => {
        requests.push({ url, headers: init?.headers, body: init?.body });
        if (url.endsWith("/source"))
          return new Response(
            JSON.stringify({ filename: "orders.parquet", size_bytes: 15, reader: { format: "parquet" } }),
          );
        if (url.endsWith("/query/json"))
          return new Response(JSON.stringify({ records: ['{"value":1}'], start_row: 0, end_of_result: true }));
        if (url.endsWith("/query/export/csv"))
          return new Response(
            JSON.stringify({ download_path: "/api/viewer/query/download/csv/ticket", expires_in_seconds: 120 }),
          );
        if (url.endsWith("/query/export/parquet"))
          return new Response(
            JSON.stringify({ download_path: "/api/viewer/query/download/parquet/ticket", expires_in_seconds: 120 }),
          );
        if (url.endsWith("/query/export/xlsx"))
          return new Response(
            JSON.stringify({ download_path: "/api/viewer/query/download/xlsx/ticket", expires_in_seconds: 120 }),
          );
        return new Response(
          JSON.stringify({
            result_id: "a".repeat(32),
            block: { columns: [], rows: [], start_row: 0, end_of_result: true },
          }),
        );
      }),
    );
    const api = createHostedApi("private-session");

    expect(await api.fetchSource()).toEqual({
      kind: "viewer_file",
      filename: "orders.parquet",
      size_bytes: 15,
      reader: { format: "parquet" },
    });
    await api.fetchRun({ sql: "SELECT 1" });
    expect(
      (await api.fetchJson({ result_id: "a".repeat(32), start_row: 0, end_row: 25, sorts: [], filters: {} })).records,
    ).toEqual(['{"value":1}']);
    expect(
      await api.fetchExport({
        format: "csv",
        resultId: "a".repeat(32),
        state: { sorts: [{ column: "id", direction: "desc" }], filters: {} },
      }),
    ).toEqual({ download_path: "/api/viewer/query/download/csv/ticket", expires_in_seconds: 120 });
    expect(
      await api.fetchExport({ format: "parquet", resultId: "a".repeat(32), state: { sorts: [], filters: {} } }),
    ).toEqual({
      download_path: "/api/viewer/query/download/parquet/ticket",
      expires_in_seconds: 120,
    });
    expect(
      await api.fetchExport({ format: "xlsx", resultId: "a".repeat(32), state: { sorts: [], filters: {} } }),
    ).toEqual({
      download_path: "/api/viewer/query/download/xlsx/ticket",
      expires_in_seconds: 120,
    });

    expect(requests.map(({ url }) => url)).toEqual([
      "/api/viewer/source",
      "/api/viewer/query/run",
      "/api/viewer/query/json",
      "/api/viewer/query/export/csv",
      "/api/viewer/query/export/parquet",
      "/api/viewer/query/export/xlsx",
    ]);
    expect(JSON.parse(requests[3].body as string)).toEqual({
      result_id: "a".repeat(32),
      sorts: [{ column: "id", direction: "desc" }],
      filters: {},
    });
    for (const request of requests) {
      expect(JSON.stringify(request.headers)).toContain("Bearer private-session");
      expect(request.url).not.toContain("private-session");
    }
  });

  it("explains a stale API that still returns raw CSV", async () => {
    vi.stubGlobal(
      "fetch",
      vi.fn(
        async () =>
          new Response("id,status\r\n1,active\r\n", {
            headers: { "Content-Type": "text/csv; charset=utf-8" },
          }),
      ),
    );
    const api = createHostedApi("private-session");

    await expect(
      api.fetchExport({ format: "csv", resultId: "a".repeat(32), state: { sorts: [], filters: {} } }),
    ).rejects.toThrow("Restart hosted-demo");
  });
});
