// @vitest-environment jsdom
import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { act, useLayoutEffect } from "react";
import { createRoot } from "react-dom/client";
import { describe, expect, it, vi } from "vitest";
import type { Preferences, SavedView, StoredViewerState, ViewerStateApi } from "./contracts";
import { useStoredViewer } from "./useStoredViewer";

describe("preference write ordering", () => {
  it("serializes rapid changes and reads the new revision before the next write", async () => {
    vi.useFakeTimers();
    vi.stubGlobal("IS_REACT_ACT_ENVIRONMENT", true);
    let finish!: (preferences: Preferences) => void;
    const api: ViewerStateApi = {
      sessionKey: "prefs",
      load: vi.fn(async () => ({
        scope: { team_id: "T1", user_id: "U1", file_id: "F1" },
        preferences: { theme: "dark" as const, revision: 0 },
        views: [],
      })),
      saveView: vi.fn(),
      deleteView: vi.fn(),
      savePreferences: vi
        .fn()
        .mockImplementationOnce(
          () =>
            new Promise<Preferences>((resolve) => {
              finish = resolve;
            }),
        )
        .mockResolvedValue({ theme: "dark", revision: 2 }),
    };
    const client = new QueryClient();
    const root = createRoot(document.createElement("div"));
    let stored!: ReturnType<typeof useStoredViewer>;
    function Harness() {
      const current = useStoredViewer(api);
      useLayoutEffect(() => {
        stored = current;
      });
      return null;
    }
    try {
      await act(async () =>
        root.render(
          <QueryClientProvider client={client}>
            <Harness />
          </QueryClientProvider>,
        ),
      );
      await act(async () => {
        await vi.advanceTimersByTimeAsync(0);
      });
      expect(stored.data?.preferences.revision).toBe(0);
      await act(async () => {
        stored.savePreferences.mutate("light");
        stored.savePreferences.mutate("dark");
      });
      expect(api.savePreferences).toHaveBeenCalledExactlyOnceWith("light", 0);
      await act(async () => {
        finish({ theme: "light", revision: 1 });
      });
      await act(async () => {
        await vi.advanceTimersByTimeAsync(0);
      });
      expect(api.savePreferences).toHaveBeenNthCalledWith(2, "dark", 1);
      expect(stored.data?.preferences).toEqual({ theme: "dark", revision: 2 });
    } finally {
      act(() => root.unmount());
      client.clear();
      vi.useRealTimers();
      vi.unstubAllGlobals();
    }
  });
});

describe("metadata read ordering", () => {
  it.each(["save-before", "save-during", "delete-before", "delete-during", "preferences-before", "preferences-during"])(
    "keeps %s from being overwritten by an older response",
    async (scenario) => {
      vi.useFakeTimers();
      vi.stubGlobal("IS_REACT_ACT_ENVIRONMENT", true);
      const view: SavedView = {
        kind: "private",
        id: "saved",
        name: "Old",
        revision: 1,
        definition: {
          version: 1,
          source: { file_id: "F1", workbook: null },
          sql: "SELECT 1",
          grid: { sorts: [], filters: {} },
          columns: [],
          result_view: "table",
        },
      };
      const initial: StoredViewerState = {
        scope: { team_id: "T1", user_id: "U1", file_id: "F1" },
        preferences: { theme: "dark", revision: 0 },
        views: [view],
      };
      const updated = { ...view, name: "New", revision: 2 };
      let finishRead!: (value: StoredViewerState) => void;
      let finishWrite!: () => void;
      const written = new Promise<void>((resolve) => {
        finishWrite = resolve;
      });
      const api: ViewerStateApi = {
        sessionKey: scenario,
        load: vi
          .fn()
          .mockResolvedValueOnce(initial)
          .mockImplementation(
            () =>
              new Promise((resolve) => {
                finishRead = resolve;
              }),
          ),
        saveView: vi.fn(async () => {
          await written;
          return updated;
        }),
        deleteView: vi.fn(async () => {
          await written;
          return { id: view.id };
        }),
        savePreferences: vi.fn(async () => {
          await written;
          return { theme: "light" as const, revision: 1 };
        }),
      };
      const client = new QueryClient();
      const root = createRoot(document.createElement("div"));
      const key = ["viewer-state", "T1", "U1", "F1"];
      let stored!: ReturnType<typeof useStoredViewer>;
      function Harness() {
        const current = useStoredViewer(api);
        useLayoutEffect(() => {
          stored = current;
        });
        return null;
      }
      try {
        await act(async () =>
          root.render(
            <QueryClientProvider client={client}>
              <Harness />
            </QueryClientProvider>,
          ),
        );
        await act(async () => {
          await vi.advanceTimersByTimeAsync(0);
        });
        expect(stored.data).toEqual(initial);
        const read = () => {
          void client.refetchQueries({ queryKey: key });
        };
        let mutation!: Promise<unknown>;
        await act(async () => {
          if (scenario.endsWith("before")) read();
          mutation = scenario.startsWith("save")
            ? stored.saveView.mutateAsync({ name: "New", definition: view.definition })
            : scenario.startsWith("delete")
              ? stored.deleteView.mutateAsync({ view_id: view.id, expected_revision: 1 })
              : stored.savePreferences.mutateAsync("light");
        });
        if (scenario.endsWith("during")) await act(async () => read());
        await act(async () => {
          finishWrite();
          await mutation;
        });
        await act(async () => {
          finishRead(initial);
          await vi.advanceTimersByTimeAsync(0);
        });
        const state = client.getQueryData<StoredViewerState>(key)!;
        expect(state.views).toEqual(
          scenario.startsWith("save") ? [updated] : scenario.startsWith("delete") ? [] : [view],
        );
        expect(state.preferences).toEqual(
          scenario.startsWith("preferences") ? { theme: "light", revision: 1 } : initial.preferences,
        );
      } finally {
        act(() => root.unmount());
        client.clear();
        vi.useRealTimers();
        vi.unstubAllGlobals();
      }
    },
  );
});
