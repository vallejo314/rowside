import { StrictMode, useCallback, useMemo, useState } from "react";
import { MantineProvider } from "@mantine/core";
import { getGridApi } from "ag-grid-community";
import { expect, it, vi } from "vitest";
import { commands, page, userEvent } from "vitest/browser";
import { render } from "vitest-browser-react";
import type { FetchQueryRows, QueryRowBlock, ResultViewState } from "../api/types";
import type { ColumnLayout, GridPosition } from "../viewer/types";
import { viewerTheme } from "./gridSetup";
import { QueryGrid } from "./QueryGrid";
import "@mantine/core/styles.css";
import "../styles.css";

const block: QueryRowBlock = {
  columns: Array.from({ length: 12 }, (_, index) => ({ name: `column_${index}`, data_type: "BIGINT" })),
  rows: [Array.from({ length: 12 }, (_, index) => index)],
  start_row: 0,
  end_of_result: true,
};
const fetchRows = async () => block;
const observedWidths: number[] = [];
const observedFlex: Array<number | null> = [];
const observedStates: Array<{ revision: number; state: ResultViewState }> = [];

it("preserves a wheel pan through a resize round trip before the grid scroll-end callback", async () => {
  await page.viewport(600, 700);
  const observed: GridPosition[] = [];
  let ready = false;
  await render(
    <MantineProvider>
      <main className="viewer viewer--dark">
        <QueryGrid
          resultId="fast-resize"
          firstBlock={block}
          theme={viewerTheme}
          fetchRows={fetchRows}
          onPositionChange={(position) => observed.push(position)}
          onViewportReady={() => {
            ready = true;
          }}
        />
      </main>
    </MantineProvider>,
  );
  await expect.poll(() => ready).toBe(true);
  const viewport = document.querySelector<HTMLElement>(".ag-grid-viewport")!;
  const geometry = await commands.resizeGridAfterWheel(page.elementLocator(viewport).selector);
  expect(geometry.before.left).toBeGreaterThan(700);
  expect(geometry.expanded.width).toBeGreaterThan(geometry.before.width);
  expect(geometry.expanded.left).toBeLessThan(geometry.before.left);
  expect(geometry.restored.width).toBe(geometry.before.width);
  expect(observed.some((position) => position.column === "column_6")).toBe(true);
  await expect.poll(() => viewport.scrollLeft).toBeGreaterThanOrEqual(720);
  expect(observed.at(-1)?.column).toBe("column_6");
  expect(observed.some((position) => position.column === "column_3")).toBe(false);
});

it("follows an animated native scrollbar click without preserving its first copied frame", async () => {
  await page.viewport(600, 700);
  const observed: GridPosition[] = [];
  let ready = false;
  const rows = (start: number, end: number): QueryRowBlock => ({
    ...block,
    start_row: start,
    rows: Array.from({ length: Math.max(0, Math.min(end, 200) - start) }, (_, row) =>
      Array.from({ length: 12 }, () => start + row),
    ),
    end_of_result: end >= 200,
  });
  await render(
    <MantineProvider>
      <main className="viewer viewer--dark">
        <QueryGrid
          resultId="scrollbar"
          firstBlock={rows(0, 50)}
          fetchRows={async (request) => rows(request.start_row, request.end_row)}
          theme={viewerTheme}
          initialPosition={{ row: 9, column: null }}
          onPositionChange={(position) => observed.push(position)}
          onViewportReady={() => {
            ready = true;
          }}
        />
      </main>
    </MantineProvider>,
  );
  await expect.poll(() => ready).toBe(true);
  const viewport = document.querySelector<HTMLElement>(".ag-grid-viewport")!;
  const scrollbar = document.querySelector<HTMLElement>(".ag-body-vertical-scroll-viewport")!;
  await expect.poll(() => scrollbar.scrollTop).toBe(viewport.scrollTop);
  const position = await commands.clickGridScrollbar(page.elementLocator(scrollbar).selector);
  expect(position.top).toBeGreaterThan(position.before + 50);
  await expect.poll(() => viewport.scrollTop).toBe(position.top);
  const api = getGridApi(page.getByRole("grid", { name: "" }).element())!;
  const row = Math.floor(position.top / api.getDisplayedRowAtIndex(0)!.rowHeight!);
  await expect.poll(() => observed.at(-1)?.row).toBe(row);
});

function ResizeHarness() {
  const [layout, setLayout] = useState<ColumnLayout[]>([]);
  const [revision, setRevision] = useState(0);
  const fetchValues = useCallback(async () => ({ kind: "values" as const, values: [String(revision)] }), [revision]);
  const observeGrid = useCallback((state: ResultViewState) => observedStates.push({ revision, state }), [revision]);
  return (
    <MantineProvider>
      <main className="viewer viewer--dark">
        <button onClick={() => setRevision((current) => current + 1)}>Refresh Callbacks</button>
        <QueryGrid
          resultId="wide-result"
          firstBlock={block}
          theme={viewerTheme}
          fetchRows={fetchRows}
          fetchValues={fetchValues}
          onResultViewStateChange={observeGrid}
          columnLayout={layout}
          onColumnLayoutChange={(next) => {
            observedWidths.push(next[0].width);
            observedFlex.push(next[0].flex);
            setLayout((current) => (JSON.stringify(current) === JSON.stringify(next) ? current : next));
          }}
        />
      </main>
    </MantineProvider>
  );
}

it("keeps a dragged width through saved-layout and callback rerenders", async () => {
  observedWidths.length = 0;
  observedFlex.length = 0;
  observedStates.length = 0;
  await page.viewport(1280, 800);
  await render(
    <StrictMode>
      <ResizeHarness />
    </StrictMode>,
  );
  await expect.element(page.getByRole("columnheader", { name: "column_0" })).toBeVisible();
  const headers = document.querySelectorAll<HTMLElement>(".ag-header-cell");
  const handle = headers[0].querySelector<HTMLElement>(".ag-header-cell-resize");
  if (!handle || !headers[1]) throw new Error("Missing column resize handle");
  const initialWidth = headers[0].getBoundingClientRect().width;

  await userEvent.dragAndDrop(handle, headers[1]);

  expect(Math.max(...observedWidths)).toBeGreaterThan(initialWidth + 20);
  await expect
    .poll(() => document.querySelector<HTMLElement>(".ag-header-cell")!.getBoundingClientRect().width)
    .toBeGreaterThan(initialWidth + 20);
  expect(observedFlex.at(-1)).toBeNull();

  await page.getByRole("button", { name: "Refresh Callbacks" }).click();
  await page.getByRole("columnheader", { name: "column_0", exact: true }).click();
  await expect
    .poll(() => observedStates.at(-1))
    .toEqual({
      revision: 1,
      state: { sorts: [{ column: "column_0", direction: "asc" }], filters: {} },
    });
  expect(document.querySelector<HTMLElement>(".ag-header-cell")!.getBoundingClientRect().width).toBeGreaterThan(
    initialWidth + 20,
  );
  expect(observedFlex.at(-1)).toBeNull();
});

it.each(["result", "view-generation"])("restores saved layout across callback changes and a new %s", async (reset) => {
  await page.viewport(1280, 800);
  const columns = [
    { name: "id", data_type: "BIGINT" },
    { name: "status", data_type: "VARCHAR" },
    { name: "note", data_type: "VARCHAR" },
  ];
  const layout: ColumnLayout[] = [
    { column: "note", data_type: "VARCHAR", width: 200, flex: null, hidden: true, pinned: null },
    { column: "status", data_type: "VARCHAR", width: 240, flex: null, hidden: false, pinned: "left" },
    { column: "id", data_type: "BIGINT", width: 180, flex: null, hidden: false, pinned: "right" },
  ];
  const initial: ResultViewState = {
    sorts: [{ column: "status", direction: "asc" }],
    filters: { status: { kind: "values", values: ["ready"] } },
  };
  const next: ResultViewState = { sorts: [{ column: "id", direction: "desc" }], filters: {} };
  const observeLayout = vi.fn();
  const observeGrid = vi.fn();
  const read = vi.fn<FetchQueryRows>(async () => ({
    columns,
    rows: [[1, "ready", null]],
    start_row: 0,
    end_of_result: true,
  }));
  function Harness() {
    const [changed, setChanged] = useState(false);
    const [lookupVersion, setLookupVersion] = useState(0);
    const fetchValues = useCallback(
      async () => ({ kind: "values" as const, values: ["ready", String(lookupVersion)] }),
      [lookupVersion],
    );
    const gridState = changed ? next : initial;
    const firstBlock = useMemo(
      () => ({
        columns,
        rows: [[changed && reset === "result" ? 2 : 1, changed && reset === "result" ? "next" : "ready", null]],
        start_row: 0,
        end_of_result: true,
      }),
      [changed],
    );
    return (
      <MantineProvider>
        <main className="viewer viewer--dark">
          <button onClick={() => setChanged(true)}>Load View</button>
          <button onClick={() => setLookupVersion((current) => current + 1)}>Refresh Lookups</button>
          <QueryGrid
            key={changed && reset === "view-generation" ? 1 : 0}
            resultId={changed && reset === "result" ? "b" : "a"}
            firstBlock={firstBlock}
            theme={viewerTheme}
            initialGridState={gridState}
            firstBlockState={changed && reset === "result" ? next : initial}
            columnLayout={layout}
            fetchRows={read}
            fetchValues={fetchValues}
            onColumnLayoutChange={observeLayout}
            onResultViewStateChange={observeGrid}
          />
        </main>
      </MantineProvider>
    );
  }
  await render(
    <StrictMode>
      <Harness />
    </StrictMode>,
  );
  await expect.element(page.getByRole("gridcell", { name: "ready", exact: true })).toBeVisible();
  await expect.poll(() => observeLayout.mock.lastCall?.[0]).toEqual(layout);
  await expect.element(page.getByRole("columnheader", { name: "note", exact: true })).not.toBeInTheDocument();
  expect(observeGrid.mock.lastCall?.[0]).toEqual(initial);
  expect(read).not.toHaveBeenCalled();

  await page.getByRole("button", { name: "Refresh Lookups" }).click();
  await page.getByRole("columnheader", { name: /status/ }).click();
  await expect.poll(() => observeGrid.mock.lastCall?.[0].sorts).toEqual([{ column: "status", direction: "desc" }]);
  expect(observeLayout.mock.lastCall?.[0]).toEqual(layout);
  await expect.poll(() => read.mock.calls.length).toBe(1);

  await page.getByRole("button", { name: "Load View" }).click();
  await expect
    .element(page.getByRole("gridcell", { name: reset === "result" ? "next" : "ready", exact: true }))
    .toBeVisible();
  await expect.poll(() => observeGrid.mock.lastCall?.[0]).toEqual(next);
  expect(observeLayout.mock.lastCall?.[0]).toEqual(layout);
  await expect.poll(() => read.mock.calls.length).toBe(reset === "result" ? 1 : 2);
  if (reset === "view-generation") {
    expect(read.mock.lastCall?.[0]).toEqual({ result_id: "a", start_row: 0, end_row: 50, ...next });
  }
});

it("observes a pending sort and retires its read when the result changes", async () => {
  let finish!: (page: QueryRowBlock) => void;
  const reply = new Promise<QueryRowBlock>((resolve) => {
    finish = resolve;
  });
  const read = vi.fn<FetchQueryRows>(() => reply);
  const observe = vi.fn();
  const old: QueryRowBlock = {
    columns: [{ name: "status", data_type: "VARCHAR" }],
    rows: [["ready"]],
    start_row: 0,
    end_of_result: true,
  };
  const next: QueryRowBlock = { ...old, rows: [["next"]] };
  function Harness() {
    const [changed, setChanged] = useState(false);
    return (
      <MantineProvider>
        <main className="viewer viewer--dark">
          <button onClick={() => setChanged(true)}>Next Result</button>
          <QueryGrid
            resultId={changed ? "next" : "old"}
            firstBlock={changed ? next : old}
            theme={viewerTheme}
            fetchRows={read}
            onResultViewStateChange={observe}
          />
        </main>
      </MantineProvider>
    );
  }
  await render(
    <StrictMode>
      <Harness />
    </StrictMode>,
  );
  await expect.element(page.getByRole("gridcell", { name: "ready", exact: true })).toBeVisible();
  await page.getByRole("columnheader", { name: "status", exact: true }).click();
  await expect
    .poll(() => observe.mock.lastCall?.[0])
    .toEqual({ sorts: [{ column: "status", direction: "asc" }], filters: {} });
  await expect.poll(() => read.mock.calls.length).toBe(1);
  const signal = read.mock.calls[0][1]!;

  await page.getByRole("button", { name: "Next Result" }).click();
  await expect.element(page.getByRole("gridcell", { name: "next", exact: true })).toBeVisible();
  expect(signal.aborted).toBe(true);
  finish({ ...old, rows: [["stale"]] });
  await reply;
  await expect.poll(() => observe.mock.lastCall?.[0]).toEqual({ sorts: [], filters: {} });
  await expect.element(page.getByRole("gridcell", { name: "stale", exact: true })).not.toBeInTheDocument();
  await expect.element(page.getByRole("alert")).not.toBeInTheDocument();
});
