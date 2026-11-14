import { afterEach, describe, expect, it, vi } from "vitest";
import { fetchDemoSource, fetchDemoSchema, fetchQueryValues, fetchQueryRun, fetchDemoJsonPage } from "./demoApi";

afterEach(() => vi.unstubAllGlobals());

describe("demo viewer API", () => {
  it("identifies the local Slack-file source", async () => {
    const source = { kind: "slack_file", filename: "example-orders.parquet" };
    vi.stubGlobal("fetch", vi.fn().mockResolvedValue(new Response(JSON.stringify(source))));

    expect(await fetchDemoSource()).toEqual(source);
  });

  it("reads ordered columns from the server", async () => {
    const schema = {
      columns: [
        { name: "id", data_type: "BIGINT" },
        { name: "status", data_type: "VARCHAR" },
      ],
    };
    const fetchMock = vi.fn().mockResolvedValue(new Response(JSON.stringify(schema), { status: 200 }));
    vi.stubGlobal("fetch", fetchMock);
    const controller = new AbortController();

    expect(await fetchDemoSchema({}, controller.signal)).toEqual(schema);
    expect(fetchMock).toHaveBeenCalledWith("/api/example/schema", { signal: controller.signal });
  });

  it("loads choices for an aliased SQL result column", async () => {
    const result = { kind: "values", values: ["active", "pending"] };
    const fetchMock = vi.fn().mockResolvedValue(new Response(JSON.stringify(result), { status: 200 }));
    vi.stubGlobal("fetch", fetchMock);
    const resultId = "a".repeat(32);

    expect(await fetchQueryValues({ resultId, column: "State Label" })).toEqual(result);
    expect(fetchMock).toHaveBeenCalledWith("/api/example/query/values", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ result_id: resultId, column: "State Label" }),
    });
  });

  it("surfaces an expired result when loading choices", async () => {
    vi.stubGlobal(
      "fetch",
      vi
        .fn()
        .mockResolvedValue(
          new Response(JSON.stringify({ detail: "SQL result expired; run the query again" }), { status: 410 }),
        ),
    );

    await expect(fetchQueryValues({ resultId: "a".repeat(32), column: "status" })).rejects.toThrow(
      "SQL result expired; run the query again",
    );
  });

  it("runs SQL once and returns a result ID with the first block", async () => {
    const result = { result_id: "a".repeat(32), block: { columns: [], rows: [], start_row: 0, end_of_result: true } };
    const fetchMock = vi.fn(async () => new Response(JSON.stringify(result)));
    vi.stubGlobal("fetch", fetchMock);

    expect(await fetchQueryRun({ sql: "SELECT * FROM data" })).toEqual(result);
    expect(fetchMock).toHaveBeenCalledWith(
      "/api/example/query/run",
      expect.objectContaining({
        body: JSON.stringify({ sql: "SELECT * FROM data", start_row: 0, end_row: 50, sorts: [], filters: {} }),
      }),
    );
  });

  it("surfaces the preview limit when Run is too large", async () => {
    vi.stubGlobal(
      "fetch",
      vi.fn(
        async () =>
          new Response(JSON.stringify({ detail: "Result exceeds 100,000 rows; add WHERE or LIMIT" }), { status: 413 }),
      ),
    );

    await expect(fetchQueryRun({ sql: "SELECT * FROM data" })).rejects.toThrow("Result exceeds 100,000 rows");
  });

  it("sends the current grid state to the demo JSON route", async () => {
    const request = {
      result_id: "a".repeat(32),
      start_row: 25,
      end_row: 50,
      sorts: [{ column: "id", direction: "desc" as const }],
      filters: {},
    };
    const response = { records: ['{"id":2}'], start_row: 25, end_of_result: true };
    const fetchMock = vi.fn(async () => new Response(JSON.stringify(response)));
    vi.stubGlobal("fetch", fetchMock);

    expect(await fetchDemoJsonPage(request)).toEqual(response);
    expect(fetchMock).toHaveBeenCalledWith(
      "/api/example/query/json",
      expect.objectContaining({
        method: "POST",
        body: JSON.stringify(request),
      }),
    );
  });
});
