// @vitest-environment jsdom
import { act, forwardRef, useEffect, useImperativeHandle, useLayoutEffect, useState } from "react";
import { MantineProvider } from "@mantine/core";
import { cleanup, render, screen } from "@testing-library/react";
import type { AgGridReact, AgGridReactProps } from "ag-grid-react";
import type { ColumnState, GridApi, IGetRowsParams } from "ag-grid-community";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import type { FetchQueryRows, QueryRow, QueryRowBlock, ResultViewState } from "../api/types";
import type { ColumnLayout } from "../viewer/types";
import { QueryGrid } from "./QueryGrid";

const block: QueryRowBlock = {
  columns: [{ name: "status", data_type: "VARCHAR" }],
  rows: [["ready"]],
  start_row: 0,
  end_of_result: true,
};
let gridProps: AgGridReactProps<QueryRow>;
let gridApi: GridApi<QueryRow>;
let mounts = 0;
const state = vi.hoisted(() => ({ columns: [] as ColumnState[], filters: {} as ResultViewState["filters"] }));

vi.mock("ag-grid-react", () => ({
  AgGridReact: forwardRef<AgGridReact<QueryRow>, AgGridReactProps<QueryRow>>(function Grid(props, ref) {
    const [id] = useState(() => ++mounts);
    const [grid] = useState(() => ({
      api: {
        getCellRanges: () => [],
        getColumnState: () => state.columns,
        getFilterModel: () => state.filters,
        isDestroyed: () => false,
      } as unknown as GridApi<QueryRow>,
    }));
    useImperativeHandle(ref, () => grid as AgGridReact<QueryRow>, [grid]);
    useLayoutEffect(() => {
      gridProps = props;
      gridApi = grid.api;
    });
    useEffect(() => () => props.datasource?.destroy?.(), [props.datasource]);
    return <div data-testid="grid" data-mount={id} />;
  }),
}));

beforeEach(() => {
  vi.stubGlobal("IS_REACT_ACT_ENVIRONMENT", true);
  vi.stubGlobal("matchMedia", (query: string) => ({
    matches: false,
    media: query,
    addEventListener: vi.fn(),
    removeEventListener: vi.fn(),
  }));
  state.columns = [];
  state.filters = {};
  mounts = 0;
});
afterEach(() => {
  cleanup();
  vi.restoreAllMocks();
  vi.unstubAllGlobals();
});

describe("grid state lifetime", () => {
  it("keeps an active page read when its observer changes and sends later state to the new observer", async () => {
    let finish!: (page: QueryRowBlock) => void;
    const fetchRows = vi.fn<FetchQueryRows>(
      () =>
        new Promise((resolve) => {
          finish = resolve;
        }),
    );
    const oldObserver = vi.fn();
    const observer = vi.fn();
    const ui = render(
      <QueryGrid
        resultId="a"
        firstBlock={block}
        theme="legacy"
        fetchRows={fetchRows}
        onResultViewStateChange={oldObserver}
      />,
    );
    const success = vi.fn();
    const fail = vi.fn();
    await act(async () => gridProps.datasource!.getRows(_page({ successCallback: success, failCallback: fail })));
    act(() =>
      gridProps.onStateUpdated!({ api: gridApi } as Parameters<NonNullable<typeof gridProps.onStateUpdated>>[0]),
    );
    const signal = fetchRows.mock.calls[0][1]!;

    ui.rerender(
      <QueryGrid
        resultId="a"
        firstBlock={block}
        theme="legacy"
        fetchRows={fetchRows}
        onResultViewStateChange={observer}
      />,
    );
    expect(signal.aborted).toBe(false);
    await act(async () => finish({ ...block, start_row: 50 }));
    expect(success).toHaveBeenCalledExactlyOnceWith([{ c0: "ready" }], 51);
    expect(fail).not.toHaveBeenCalled();

    state.filters = { status: { kind: "values", values: ["ready"] } };
    act(() =>
      gridProps.onStateUpdated!({ api: gridApi } as Parameters<NonNullable<typeof gridProps.onStateUpdated>>[0]),
    );
    expect(oldObserver).toHaveBeenCalledTimes(1);
    expect(observer).toHaveBeenCalledExactlyOnceWith(
      {
        sorts: [],
        filters: { status: { kind: "values", values: ["ready"] } },
      },
      false,
    );
  });

  it("owns its initial filter model independently of the caller", () => {
    const initial: ResultViewState = { sorts: [], filters: { status: { kind: "values", values: ["ready"] } } };
    render(<QueryGrid resultId="a" firstBlock={block} theme="legacy" initialGridState={initial} />);
    const filters = gridProps.initialState!.filter!.filterModel!;
    (filters.status as { values: string[] }).values.push("grid-only");
    expect(initial.filters.status).toEqual({ kind: "values", values: ["ready"] });
  });

  it("keeps initialization fixed during observed-state rerenders", () => {
    const ui = render(<QueryGrid resultId="a" firstBlock={block} theme="legacy" />);
    const initial = gridProps.initialState;
    ui.rerender(
      <QueryGrid
        resultId="a"
        firstBlock={block}
        theme="legacy"
        initialGridState={{ sorts: [{ column: "status", direction: "desc" }], filters: {} }}
      />,
    );
    expect(gridProps.initialState).toBe(initial);
  });

  it("starts a fresh grid for a new result without requiring a caller key", () => {
    const ui = render(<QueryGrid resultId="a" firstBlock={block} theme="legacy" />);
    const oldMount = screen.getByTestId("grid").dataset.mount;
    ui.rerender(
      <QueryGrid
        resultId="b"
        firstBlock={block}
        theme="legacy"
        initialGridState={{ sorts: [{ column: "status", direction: "desc" }], filters: {} }}
      />,
    );
    expect(screen.getByTestId("grid").dataset.mount).not.toBe(oldMount);
    expect(gridProps.initialState!.sort!.sortModel).toEqual([{ colId: "status", sort: "desc" }]);
  });

  it("clears old paging feedback when the result changes", async () => {
    const fetchRows = vi.fn<FetchQueryRows>().mockRejectedValue(new Error("old page failed"));
    const ui = render(
      <MantineProvider>
        <QueryGrid resultId="a" firstBlock={block} theme="legacy" fetchRows={fetchRows} />
      </MantineProvider>,
    );
    await act(async () => gridProps.datasource!.getRows(_page()));
    expect(screen.getByRole("alert").textContent).toContain("old page failed");
    ui.rerender(
      <MantineProvider>
        <QueryGrid resultId="b" firstBlock={block} theme="legacy" fetchRows={fetchRows} />
      </MantineProvider>,
    );
    expect(screen.queryByRole("alert")).toBeNull();
    expect(gridProps.loading).toBe(false);
  });

  it("restores order, hidden columns, pinning, fixed and flexible widths", () => {
    const layout: ColumnLayout[] = [
      { column: "name", data_type: "VARCHAR", width: 240, flex: null, hidden: false, pinned: "left" },
      { column: "id", data_type: "BIGINT", width: 180, flex: 2, hidden: true, pinned: "right" },
    ];
    render(<QueryGrid resultId="a" firstBlock={block} theme="legacy" columnLayout={layout} />);
    expect(gridProps.initialState).toMatchObject({
      columnOrder: { orderedColIds: ["name", "id"] },
      columnSizing: {
        columnSizingModel: [
          { colId: "name", width: 240 },
          { colId: "id", width: 180, flex: 2 },
        ],
      },
      columnVisibility: { hiddenColIds: ["id"] },
      columnPinning: { leftColIds: ["name"], rightColIds: ["id"] },
    });
  });

  it("observes ordered sorts and a copied filter model alongside current column settings", () => {
    const observeGrid = vi.fn();
    const observeColumns = vi.fn();
    const twoColumns = { ...block, columns: [...block.columns, { name: "id", data_type: "BIGINT" }] };
    render(
      <QueryGrid
        resultId="a"
        firstBlock={twoColumns}
        theme="legacy"
        onResultViewStateChange={observeGrid}
        onColumnLayoutChange={observeColumns}
      />,
    );
    state.columns = [
      { colId: "status", width: 240, flex: null, hide: false, pinned: "left", sort: "asc", sortIndex: 1 },
      { colId: "id", width: 180, flex: 2, hide: true, pinned: "right", sort: "desc", sortIndex: 0 },
    ];
    state.filters = { status: { kind: "values", values: ["ready"] } };
    act(() =>
      gridProps.onStateUpdated!({ api: gridApi } as Parameters<NonNullable<typeof gridProps.onStateUpdated>>[0]),
    );
    expect(observeGrid).toHaveBeenCalledExactlyOnceWith(
      {
        sorts: [
          { column: "id", direction: "desc" },
          { column: "status", direction: "asc" },
        ],
        filters: state.filters,
      },
      false,
    );
    expect(observeColumns).toHaveBeenCalledExactlyOnceWith(
      [
        { column: "status", data_type: "VARCHAR", width: 240, flex: null, hidden: false, pinned: "left" },
        { column: "id", data_type: "BIGINT", width: 180, flex: 2, hidden: true, pinned: "right" },
      ],
      false,
    );
    expect(observeGrid.mock.calls[0][0].filters).not.toBe(state.filters);
  });
});

function _page(overrides: Partial<IGetRowsParams<QueryRow>> = {}): IGetRowsParams<QueryRow> {
  return {
    startRow: 50,
    endRow: 100,
    sortModel: [],
    filterModel: {},
    successCallback: vi.fn(),
    failCallback: vi.fn(),
    api: gridApi,
    context: {},
    ...overrides,
  };
}
