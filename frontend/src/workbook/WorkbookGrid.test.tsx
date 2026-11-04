// @vitest-environment jsdom
import { act } from "react";
import { cleanup, render, waitFor } from "@testing-library/react";
import type { CellRangeParams, GridApi } from "ag-grid-community";
import { afterEach, describe, expect, it, vi } from "vitest";
import { WorkbookGrid } from "./WorkbookGrid";
import type { WorkbookPreview } from "./contracts";

type MockRange = {
  startRow: { rowIndex: number };
  endRow: { rowIndex: number };
  columns: { getColId: () => string }[];
};
type MockProps = {
  onGridReady: (event: { api: GridApi }) => void;
  onRangeSelectionChanged: (event: { api: GridApi }) => void;
};
const state = vi.hoisted(() => ({
  props: null as MockProps | null,
  ranges: [] as MockRange[],
  api: null as GridApi | null,
}));
vi.mock("../grid/gridSetup", () => ({ viewerTheme: {} }));
vi.mock("ag-grid-react", async () => {
  const { useEffect } = await import("react");
  return {
    AgGridReact: (props: MockProps) => {
      state.props = props;
      useEffect(() => {
        state.props?.onGridReady({ api: state.api! });
      }, []);
      return <div>Source grid</div>;
    },
  };
});

afterEach(() => {
  cleanup();
  vi.unstubAllGlobals();
});

describe("worksheet selection synchronization", () => {
  it("ignores delayed programmatic callbacks instead of clipping a native Table to the preview", async () => {
    vi.stubGlobal("IS_REACT_ACT_ENVIRONMENT", true);
    state.ranges = [];
    const api = {
      getCellRanges: () => state.ranges,
      clearCellSelection: () => {
        state.ranges = [];
        queueMicrotask(() => state.props?.onRangeSelectionChanged({ api: state.api! }));
      },
      addCellRange: (range: CellRangeParams) => {
        state.ranges = [
          {
            startRow: { rowIndex: range.rowStartIndex! },
            endRow: { rowIndex: range.rowEndIndex! },
            columns: range.columns!.map((column) => ({ getColId: () => String(column) })),
          },
        ];
        queueMicrotask(() => state.props?.onRangeSelectionChanged({ api: state.api! }));
      },
    };
    state.api = api as unknown as GridApi;
    const preview: WorkbookPreview = { rectangle: { top: 4, left: 2, bottom: 53, right: 21 }, rows: [], merges: [] };
    const selected = { top: 4, left: 2, bottom: 212, right: 7 };
    const onSelect = vi.fn();
    const { container, rerender } = render(
      <WorkbookGrid preview={preview} selectedRectangle={selected} onSelect={onSelect} />,
    );
    await waitFor(() => expect(state.ranges[0].endRow.rowIndex).toBe(49));
    expect(onSelect).not.toHaveBeenCalled();
    rerender(
      <WorkbookGrid
        preview={preview}
        selectedRectangle={{ top: 10, left: 4, bottom: 11, right: 5 }}
        onSelect={onSelect}
      />,
    );
    await waitFor(() => expect(state.ranges[0].startRow.rowIndex).toBe(6));
    expect(state.ranges[0].columns.map((column) => column.getColId())).toEqual(["4", "5"]);
    expect(onSelect).not.toHaveBeenCalled();
    rerender(
      <WorkbookGrid
        preview={preview}
        selectedRectangle={{ top: 100, left: 2, bottom: 200, right: 7 }}
        onSelect={onSelect}
      />,
    );
    await waitFor(() => expect(state.ranges).toEqual([]));
    expect(onSelect).not.toHaveBeenCalled();
    state.ranges = [{ startRow: { rowIndex: 1 }, endRow: { rowIndex: 2 }, columns: [{ getColId: () => "2" }] }];
    await act(async () => state.props?.onRangeSelectionChanged({ api: state.api! }));
    expect(onSelect).toHaveBeenCalledExactlyOnceWith({ top: 5, bottom: 6, left: 2, right: 2 });
    rerender(<WorkbookGrid preview={preview} selectedRectangle={selected} onSelect={onSelect} disabled />);
    expect(container.querySelector<HTMLElement>(".workbook-grid")?.hasAttribute("inert")).toBe(true);
    await act(async () => state.props?.onRangeSelectionChanged({ api: state.api! }));
    expect(onSelect).toHaveBeenCalledOnce();
  });
});
