// @vitest-environment jsdom
import { act, forwardRef, useImperativeHandle, useLayoutEffect } from "react";
import { cleanup, render } from "@testing-library/react";
import type { AgGridReact, AgGridReactProps } from "ag-grid-react";
import type { ColDef } from "ag-grid-community";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import type { QueryRow } from "../api/types";
import { QueryGrid } from "./QueryGrid";

let gridProps: AgGridReactProps<QueryRow>;
const gridState = vi.hoisted(() => ({
  filters: {} as Record<string, unknown>,
  ranges: [] as Array<{
    startRow: { rowIndex: number };
    endRow: { rowIndex: number };
    columns: Array<{ getColId: () => string }>;
  }>,
}));

beforeEach(() => {
  vi.spyOn(document, "hasFocus").mockReturnValue(true);
  gridState.filters = {};
  gridState.ranges = [];
});
afterEach(() => vi.restoreAllMocks());

vi.mock("ag-grid-react", () => ({
  AgGridReact: forwardRef<AgGridReact<QueryRow>, AgGridReactProps<QueryRow>>(function Grid(props, ref) {
    useImperativeHandle(
      ref,
      () =>
        ({
          api: {
            getCellRanges: () => gridState.ranges,
            getColumnState: () => [],
            getFilterModel: () => gridState.filters,
            isDestroyed: () => false,
          },
        }) as unknown as AgGridReact<QueryRow>,
      [],
    );
    useLayoutEffect(() => {
      gridProps = props;
    });
    return <div />;
  }),
}));

describe("grid clipboard feedback", () => {
  it.each(["new-copy", "selection", "filters", "result", "unmount"])(
    "skips legacy fallback after %s retires a copy",
    async (change) => {
      vi.stubGlobal("IS_REACT_ACT_ENVIRONMENT", true);
      let reject!: (error: Error) => void;
      const old = new Promise<void>((_resolve, fail) => {
        reject = fail;
      });
      const writeText = vi.fn().mockReturnValueOnce(old).mockResolvedValue(undefined);
      Object.defineProperty(navigator, "clipboard", { configurable: true, value: { writeText } });
      Object.defineProperty(document, "execCommand", { configurable: true, value: vi.fn(() => true) });
      const block = { columns: [], rows: [], start_row: 0, end_of_result: true };
      const ui = render(<QueryGrid resultId="result-a" firstBlock={block} theme="legacy" />);
      try {
        act(() =>
          gridProps.sendToClipboard!({ data: "old" } as Parameters<
            NonNullable<AgGridReactProps<QueryRow>["sendToClipboard"]>
          >[0]),
        );
        if (change === "new-copy")
          await act(async () =>
            gridProps.sendToClipboard!({ data: "new" } as Parameters<
              NonNullable<AgGridReactProps<QueryRow>["sendToClipboard"]>
            >[0]),
          );
        else if (change === "selection") {
          gridState.ranges = [
            { startRow: { rowIndex: 0 }, endRow: { rowIndex: 0 }, columns: [{ getColId: () => "c0" }] },
          ];
          act(() =>
            gridProps.onRangeSelectionChanged!(
              {} as Parameters<NonNullable<AgGridReactProps<QueryRow>["onRangeSelectionChanged"]>>[0],
            ),
          );
        } else if (change === "filters") gridState.filters = { status: { kind: "values", values: ["A"] } };
        else if (change === "result") ui.rerender(<QueryGrid resultId="result-b" firstBlock={block} theme="legacy" />);
        else ui.unmount();
        await act(async () => {
          reject(new Error("old copy blocked"));
          await old.catch(() => {});
        });
        expect(document.execCommand).not.toHaveBeenCalled();
        expect(document.querySelector("textarea")).toBeNull();
        expect(ui.container.querySelector('[role="alert"]')).toBeNull();
      } finally {
        cleanup();
        vi.unstubAllGlobals();
      }
    },
  );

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
      expect(fetchValues).toHaveBeenCalledExactlyOnceWith(
        { resultId: "result-a", column: "status" },
        controller.signal,
      );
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
