import { afterEach, describe, expect, it, vi } from "vitest";
import { fetchExampleSchema, fetchExampleValues, fetchQueryValues } from "./apiMetadata";

afterEach(() => vi.unstubAllGlobals());

describe("example metadata API", () => {
  it("reads ordered columns from the server", async () => {
    const schema = { columns: [{ name: "id", data_type: "BIGINT" }, { name: "status", data_type: "VARCHAR" }] };
    const fetchMock = vi.fn().mockResolvedValue(new Response(JSON.stringify(schema), { status: 200 }));
    vi.stubGlobal("fetch", fetchMock);
    const controller = new AbortController();

    expect(await fetchExampleSchema(controller.signal)).toEqual(schema);
    expect(fetchMock).toHaveBeenCalledWith("/api/example/schema", { signal: controller.signal });
  });

  it("passes the column name to the capped distinct-value endpoint", async () => {
    const result = { kind: "values", values: ["active", null] };
    const fetchMock = vi.fn().mockResolvedValue(new Response(JSON.stringify(result), { status: 200 }));
    vi.stubGlobal("fetch", fetchMock);

    expect(await fetchExampleValues("status/label")).toEqual(result);
    expect(fetchMock).toHaveBeenCalledWith("/api/example/values?column=status%2Flabel");
  });

  it("surfaces a missing-fixture error instead of returning choices", async () => {
    vi.stubGlobal("fetch", vi.fn().mockResolvedValue(
      new Response(JSON.stringify({ detail: "Generate the fixture" }), { status: 503 }),
    ));

    await expect(fetchExampleValues("status")).rejects.toThrow("Generate the fixture");
  });

  it("loads choices for an aliased SQL result column", async () => {
    const result = { kind: "values", values: ["active", "pending"] };
    const fetchMock = vi.fn().mockResolvedValue(new Response(JSON.stringify(result), { status: 200 }));
    vi.stubGlobal("fetch", fetchMock);
    const sql = 'SELECT status AS "State Label" FROM data';

    expect(await fetchQueryValues(sql, "State Label")).toEqual(result);
    expect(fetchMock).toHaveBeenCalledWith("/api/example/query/values", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ sql, column: "State Label" }),
    });
  });
});
