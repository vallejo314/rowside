import { afterEach, describe, expect, it, vi } from "vitest";
import { fetchDemoSource, fetchExampleSchema, fetchQueryValues } from "./apiMetadata";

afterEach(() => vi.unstubAllGlobals());

describe("example metadata API", () => {
  it("identifies the local Slack-file source", async () => {
    const source = { kind: "slack_file", filename: "example-orders.parquet" };
    vi.stubGlobal("fetch", vi.fn().mockResolvedValue(new Response(JSON.stringify(source))));

    expect(await fetchDemoSource()).toEqual(source);
  });

  it("reads ordered columns from the server", async () => {
    const schema = { columns: [{ name: "id", data_type: "BIGINT" }, { name: "status", data_type: "VARCHAR" }] };
    const fetchMock = vi.fn().mockResolvedValue(new Response(JSON.stringify(schema), { status: 200 }));
    vi.stubGlobal("fetch", fetchMock);
    const controller = new AbortController();

    expect(await fetchExampleSchema(controller.signal)).toEqual(schema);
    expect(fetchMock).toHaveBeenCalledWith("/api/example/schema", { signal: controller.signal });
  });

  it("loads choices for an aliased SQL result column", async () => {
    const result = { kind: "values", values: ["active", "pending"] };
    const fetchMock = vi.fn().mockResolvedValue(new Response(JSON.stringify(result), { status: 200 }));
    vi.stubGlobal("fetch", fetchMock);
    const resultId = "a".repeat(32);

    expect(await fetchQueryValues(resultId, "State Label")).toEqual(result);
    expect(fetchMock).toHaveBeenCalledWith("/api/example/query/values", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ result_id: resultId, column: "State Label" }),
    });
  });

  it("surfaces an expired result when loading choices", async () => {
    vi.stubGlobal("fetch", vi.fn().mockResolvedValue(new Response(
      JSON.stringify({ detail: "SQL result expired; run the query again" }), { status: 410 },
    )));

    await expect(fetchQueryValues("a".repeat(32), "status")).rejects.toThrow("SQL result expired; run the query again");
  });
});
