// @vitest-environment jsdom
import { act, forwardRef, useImperativeHandle, useLayoutEffect } from "react";
import { createRoot } from "react-dom/client";
import type { AgGridReact, AgGridReactProps } from "ag-grid-react";
import { describe, expect, it, vi } from "vitest";
import type { QueryRow } from "../api/contracts";
import { QueryGrid } from "./QueryGrid";

let gridProps: AgGridReactProps<QueryRow>;

vi.mock("ag-grid-react", () => ({
  AgGridReact: forwardRef<AgGridReact<QueryRow>, AgGridReactProps<QueryRow>>(function Grid(props, ref) {
    useImperativeHandle(ref, () => ({ api: { getCellRanges: () => [] } }) as unknown as AgGridReact<QueryRow>);
    useLayoutEffect(() => {
      gridProps = props;
    });
    return <div />;
  }),
}));

describe("grid clipboard feedback", () => {
  it("shows browser denial from the supplied clipboard writer", async () => {
    vi.stubGlobal("IS_REACT_ACT_ENVIRONMENT", true);
    Object.defineProperty(navigator, "clipboard", { configurable: true, value: undefined });
    Object.defineProperty(document, "execCommand", { configurable: true, value: vi.fn(() => false) });
    const container = document.createElement("div");
    const root = createRoot(container);
    try {
      act(() =>
        root.render(
          <QueryGrid
            resultId="result-a"
            firstBlock={{ columns: [], rows: [], start_row: 0, end_of_result: true }}
            theme="legacy"
          />,
        ),
      );
      await act(async () => {
        gridProps.sendToClipboard!({ data: "cells" } as Parameters<
          NonNullable<AgGridReactProps<QueryRow>["sendToClipboard"]>
        >[0]);
      });
      expect(container.querySelector('[role="alert"]')?.textContent).toContain("Copy was blocked by the browser.");
    } finally {
      act(() => root.unmount());
      vi.unstubAllGlobals();
    }
  });

  it.each([true, false])(
    "retains the latest copy feedback when its success is %s and an older attempt finishes late",
    async (latestSucceeds) => {
      vi.stubGlobal("IS_REACT_ACT_ENVIRONMENT", true);
      const completions: Array<{ resolve: () => void; reject: (reason: Error) => void }> = [];
      const writeText = vi.fn(
        () =>
          new Promise<void>((resolve, reject) => {
            completions.push({ resolve, reject });
          }),
      );
      Object.defineProperty(navigator, "clipboard", { configurable: true, value: { writeText } });
      Object.defineProperty(document, "execCommand", { configurable: true, value: vi.fn(() => false) });
      const container = document.createElement("div");
      const root = createRoot(container);
      try {
        act(() =>
          root.render(
            <QueryGrid
              resultId="result-a"
              firstBlock={{ columns: [], rows: [], start_row: 0, end_of_result: true }}
              theme="legacy"
            />,
          ),
        );
        act(() => {
          gridProps.sendToClipboard!({ data: "older" } as Parameters<
            NonNullable<AgGridReactProps<QueryRow>["sendToClipboard"]>
          >[0]);
          gridProps.sendToClipboard!({ data: "latest" } as Parameters<
            NonNullable<AgGridReactProps<QueryRow>["sendToClipboard"]>
          >[0]);
        });
        expect(writeText.mock.calls).toHaveLength(2);
        await act(async () => {
          if (latestSucceeds) completions[1].resolve();
          else completions[1].reject(new Error("clipboard blocked"));
        });
        expect(container.querySelector('[role="alert"]') !== null).toBe(!latestSucceeds);
        await act(async () => {
          if (latestSucceeds) completions[0].reject(new Error("older clipboard blocked"));
          else completions[0].resolve();
        });
        expect(container.querySelector('[role="alert"]') !== null).toBe(!latestSucceeds);
      } finally {
        act(() => root.unmount());
        vi.unstubAllGlobals();
      }
    },
  );
});
