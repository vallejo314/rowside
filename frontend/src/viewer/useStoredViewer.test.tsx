// @vitest-environment jsdom
import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { act } from "react";
import { renderHook } from "@testing-library/react";
import { describe, expect, it, vi } from "vitest";
import type { Preferences, StoredViewerState, ViewerStateApi } from "./contracts";
import { savedViewFactory } from "./testFactories";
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
    const { result, unmount } = renderHook(() => useStoredViewer(api), {
      wrapper: ({ children }) => <QueryClientProvider client={client}>{children}</QueryClientProvider>,
    });
    try {
      await act(async () => {
        await vi.advanceTimersByTimeAsync(0);
      });
      expect(result.current.data?.preferences.revision).toBe(0);
      await act(async () => {
        result.current.savePreferences.mutate("light");
        result.current.savePreferences.mutate("dark");
      });
      expect(api.savePreferences).toHaveBeenCalledExactlyOnceWith("light", 0);
      await act(async () => {
        finish({ theme: "light", revision: 1 });
      });
      await act(async () => {
        await vi.advanceTimersByTimeAsync(0);
      });
      expect(api.savePreferences).toHaveBeenNthCalledWith(2, "dark", 1);
      expect(result.current.data?.preferences).toEqual({ theme: "dark", revision: 2 });
    } finally {
      unmount();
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
      const view = savedViewFactory.build({
        id: "saved",
        name: "Old",
        definition: { sql: "SELECT 1" },
      });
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
      const key = ["viewer-state", "T1", "U1", "F1"];
      const { result, unmount } = renderHook(() => useStoredViewer(api), {
        wrapper: ({ children }) => <QueryClientProvider client={client}>{children}</QueryClientProvider>,
      });
      try {
        await act(async () => {
          await vi.advanceTimersByTimeAsync(0);
        });
        expect(result.current.data).toEqual(initial);
        const read = () => {
          void client.refetchQueries({ queryKey: key });
        };
        let mutation!: Promise<unknown>;
        await act(async () => {
          if (scenario.endsWith("before")) read();
          mutation = scenario.startsWith("save")
            ? result.current.saveView.mutateAsync({ name: "New", definition: view.definition })
            : scenario.startsWith("delete")
              ? result.current.deleteView.mutateAsync({ view_id: view.id, expected_revision: 1 })
              : result.current.savePreferences.mutateAsync("light");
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
        unmount();
        client.clear();
        vi.useRealTimers();
        vi.unstubAllGlobals();
      }
    },
  );
});
