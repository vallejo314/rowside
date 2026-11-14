import { afterEach, describe, expect, it, vi } from "vitest";
import { createHostedApi } from "./hostedApi";
import { fetchQueryRun } from "./demoApi";

afterEach(() => vi.unstubAllGlobals());

describe("saved-view requests", () => {
  it("authenticates metadata reads and writes and sends optimistic revisions", async () => {
    const fetchMock = vi.fn(async () => new Response("{}"));
    vi.stubGlobal("fetch", fetchMock);
    const api = createHostedApi("session-token");
    const request = {
      name: "Open",
      definition: {
        version: 1 as const,
        source: { file_id: "F1", workbook: null },
        sql: "SELECT 1",
        grid: { sorts: [], filters: {} },
        columns: [],
        result_view: "table" as const,
      },
    };
    await api.state!.load();
    await api.state!.saveView(request);
    await api.state!.savePreferences({ theme: "light", expected_revision: 3 });
    await api.state!.deleteView({ view_id: "view-1", expected_revision: 2 });
    expect(fetchMock).toHaveBeenNthCalledWith(1, "/api/viewer/state", {
      headers: { Authorization: "Bearer session-token" },
      signal: undefined,
    });
    expect(fetchMock).toHaveBeenNthCalledWith(
      2,
      "/api/viewer/views",
      expect.objectContaining({ body: JSON.stringify(request) }),
    );
    expect(fetchMock).toHaveBeenNthCalledWith(
      3,
      "/api/viewer/preferences",
      expect.objectContaining({ body: JSON.stringify({ theme: "light", expected_revision: 3 }) }),
    );
    expect(fetchMock).toHaveBeenNthCalledWith(
      4,
      "/api/viewer/views/delete",
      expect.objectContaining({
        method: "POST",
        body: JSON.stringify({ view_id: "view-1", expected_revision: 2 }),
      }),
    );
    for (const [url, init] of fetchMock.mock.calls as unknown as [string, RequestInit][]) {
      expect(new Headers(init.headers).get("Authorization")).toBe("Bearer session-token");
      expect(url).not.toContain("session-token");
    }
  });

  it("uses the same restored filters and sorts in hosted and demo Run requests", async () => {
    const fetchMock = vi.fn(async () => new Response("{}"));
    vi.stubGlobal("fetch", fetchMock);
    const grid = {
      sorts: [{ column: "status", direction: "desc" as const }],
      filters: { status: { kind: "values" as const, values: ["open"] } },
    };
    await createHostedApi("token").fetchRun({ sql: "SELECT * FROM data LIMIT 10", state: grid });
    await fetchQueryRun({ sql: "SELECT * FROM data LIMIT 10", state: grid });
    for (const [, init] of fetchMock.mock.calls as unknown as [string, RequestInit][]) {
      expect(JSON.parse(init.body as string)).toEqual({
        sql: "SELECT * FROM data LIMIT 10",
        start_row: 0,
        end_row: 50,
        ...grid,
      });
    }
  });
});
