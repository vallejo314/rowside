// @vitest-environment jsdom
import { act, forwardRef, useImperativeHandle, useLayoutEffect } from "react";
import { cleanup, render } from "@testing-library/react";
import type { AgGridReact, AgGridReactProps } from "ag-grid-react";
import type { ColDef } from "ag-grid-community";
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
  it("binds value-choice requests to their result, column and cancellation signal", async () => {
    vi.stubGlobal("IS_REACT_ACT_ENVIRONMENT", true);
    const fetchValues = vi.fn(async () => ({ kind: "values" as const, values: ["A"] }));
    render(
      <QueryGrid
        resultId="result-a"
        firstBlock={{
          columns: [{ name: "status", data_type: "VARCHAR" }],
          rows: [["A"]],
          start_row: 0,
          end_of_result: true,
        }}
        theme="legacy"
        fetchValues={fetchValues}
      />,
    );
    try {
      const params = (gridProps.columnDefs![0] as ColDef<QueryRow>).filterParams;
      expect(params.resultId).toBe("result-a");
      expect(params.columnLabel).toBe("status");
      const controller = new AbortController();
      await act(async () => {
        await params.loadValues(controller.signal);
      });
      expect(fetchValues).toHaveBeenCalledExactlyOnceWith("result-a", "status", controller.signal);
    } finally {
      cleanup();
      vi.unstubAllGlobals();
    }
  });

  it("shows browser denial from the supplied clipboard writer", async () => {
    vi.stubGlobal("IS_REACT_ACT_ENVIRONMENT", true);
    Object.defineProperty(navigator, "clipboard", { configurable: true, value: undefined });
    Object.defineProperty(document, "execCommand", { configurable: true, value: vi.fn(() => false) });
    const { container } = render(
      <QueryGrid
        resultId="result-a"
        firstBlock={{ columns: [], rows: [], start_row: 0, end_of_result: true }}
        theme="legacy"
      />,
    );
    try {
      await act(async () => {
        gridProps.sendToClipboard!({ data: "cells" } as Parameters<
          NonNullable<AgGridReactProps<QueryRow>["sendToClipboard"]>
        >[0]);
      });
      expect(container.querySelector('[role="alert"]')?.textContent).toContain("Copy was blocked by the browser.");
    } finally {
      cleanup();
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
      const { container } = render(
        <QueryGrid
          resultId="result-a"
          firstBlock={{ columns: [], rows: [], start_row: 0, end_of_result: true }}
          theme="legacy"
        />,
      );
      try {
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
        cleanup();
        vi.unstubAllGlobals();
      }
    },
  );
});
