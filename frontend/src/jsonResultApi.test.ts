import { afterEach, describe, expect, it, vi } from "vitest";
import { fetchDemoJsonPage, validateJsonRecords } from "./jsonResultApi";

afterEach(() => vi.unstubAllGlobals());

describe("JSON result pages", () => {
  it("validates records without rounding their displayed digits", () => {
    expect(() => validateJsonRecords(['{"id":9007199254740993}'])).not.toThrow();
    expect(() => validateJsonRecords(['{"reading":NaN}'])).toThrow("values JSON cannot represent");
  });

  it("sends the current grid state to the demo JSON route", async () => {
    const request = {
      result_id: "a".repeat(32), start_row: 25, end_row: 50,
      sorts: [{ column: "id", direction: "desc" as const }], filters: {},
    };
    const response = { records: ['{"id":2}'], start_row: 25, end_of_result: true };
    const fetchMock = vi.fn(async () => new Response(JSON.stringify(response)));
    vi.stubGlobal("fetch", fetchMock);

    expect(await fetchDemoJsonPage(request)).toEqual(response);
    expect(fetchMock).toHaveBeenCalledWith("/api/example/query/json", expect.objectContaining({
      method: "POST", body: JSON.stringify(request),
    }));
  });
});
