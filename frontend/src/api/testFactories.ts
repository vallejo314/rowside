import { Factory } from "fishery";
import { vi, type Mock } from "vitest";
import type { QueryRunResponse } from "./types";

const queryRunResponseFactory = Factory.define<QueryRunResponse>(({ sequence }) => ({
  result_id: `result-${sequence}`,
  block: {
    columns: [{ name: "id", data_type: "INTEGER" }],
    rows: [[1]],
    start_row: 0,
    end_of_result: true,
  },
}));

/** Stub fetch with a fresh JSON response per call; callers restore globals in afterEach. */
function stubJsonResponse(body: unknown, init?: ResponseInit): Mock<typeof fetch> {
  const fetcher = vi.fn<typeof fetch>(async () => Response.json(body, init));
  vi.stubGlobal("fetch", fetcher);
  return fetcher;
}

export { queryRunResponseFactory, stubJsonResponse };
