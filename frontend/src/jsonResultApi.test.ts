import { afterEach, describe, expect, it, vi } from "vitest";
import { fetchDemoJsonPage, formatJsonPage, validateJsonRecords } from "./jsonResultApi";

afterEach(() => vi.unstubAllGlobals());

describe("JSON result pages", () => {
  it("keeps large integer digits while building a valid page array", () => {
    const text = formatJsonPage([
      '{\n    "id": 9007199254740993,\n    "status": null\n}',
      '{\n    "id": 2\n}',
    ]);
    expect(text).toContain("9007199254740993");
    expect(JSON.parse(text)).toHaveLength(2);
    expect(() => validateJsonRecords(['{"id":9007199254740993}'])).not.toThrow();
    expect(() => validateJsonRecords(['{"reading":NaN}'])).toThrow("values JSON cannot represent");
    expect(formatJsonPage([])).toBe("[]");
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
