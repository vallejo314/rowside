// @vitest-environment jsdom
import { act, cleanup, renderHook } from "@testing-library/react";
import type { GridApi } from "ag-grid-community";
import { afterEach, expect, it, vi } from "vitest";
import type { QueryRow } from "../api/types";
import { useGridPosition } from "./useGridPosition";

afterEach(cleanup);

it("loads a distant row before reporting readiness and navigates only once", () => {
  const { api, loaded } = _grid();
  const changed = vi.fn();
  const ready = vi.fn();
  const { result, rerender } = renderHook(
    ({ row }) =>
      useGridPosition({
        initialPosition: { row, column: "note" },
        onPositionChange: changed,
        onViewportReady: ready,
      }),
    { initialProps: { row: 120 } },
  );
  act(() => result.current.firstDataRendered(api));
  expect(api.ensureIndexVisible).toHaveBeenCalledWith(120, "top");
  expect(api.ensureColumnVisible).toHaveBeenCalledWith("note", "start");
  expect(ready).not.toHaveBeenCalled();
  loaded.add(120);
  act(() => result.current.reportPosition(api));
  expect(ready).toHaveBeenCalledOnce();
  expect(changed).not.toHaveBeenCalled();
  rerender({ row: 250 });
  act(() => result.current.reportPosition(api));
  expect(api.ensureIndexVisible).toHaveBeenCalledOnce();
  expect(ready).toHaveBeenCalledOnce();
});

it("records the top visible row instead of the buffered render start", () => {
  const { api, viewport, loaded } = _grid();
  viewport.top = 2403;
  loaded.add(120);
  const changed = vi.fn();
  const { result } = renderHook(() => useGridPosition({ onPositionChange: changed }));
  act(() => result.current.firstDataRendered(api));
  expect(api.getFirstDisplayedRowIndex()).toBe(110);
  expect(changed).toHaveBeenLastCalledWith({ row: 120, column: null });
});

it("keeps a user's pan made before the first page renders", () => {
  const { api, viewport, loaded } = _grid();
  const changed = vi.fn();
  const { result } = renderHook(() =>
    useGridPosition({ initialPosition: { row: 120, column: "note" }, onPositionChange: changed }),
  );
  act(() => result.current.interrupt());
  viewport.top = 200;
  loaded.add(10);
  act(() => result.current.firstDataRendered(api));
  expect(api.ensureIndexVisible).not.toHaveBeenCalled();
  expect(changed).toHaveBeenLastCalledWith({ row: 10, column: null });
});

it("clamps a row anchor when the recreated result has become shorter", () => {
  const { api, loaded } = _grid(12);
  loaded.add(11);
  const changed = vi.fn();
  const { result } = renderHook(() =>
    useGridPosition({ initialPosition: { row: 120, column: null }, onPositionChange: changed }),
  );
  act(() => result.current.firstDataRendered(api));
  expect(api.ensureIndexVisible).toHaveBeenCalledWith(11, "top");
  expect(changed).toHaveBeenLastCalledWith({ row: 11, column: null });
});

it("clears the row anchor when the recreated result is empty", () => {
  const { api } = _grid(0);
  const changed = vi.fn();
  const ready = vi.fn();
  const { result } = renderHook(() =>
    useGridPosition({
      initialPosition: { row: 120, column: "note" },
      onPositionChange: changed,
      onViewportReady: ready,
    }),
  );
  act(() => result.current.reportPosition(api));
  act(() => result.current.firstDataRendered(api));
  expect(api.ensureIndexVisible).not.toHaveBeenCalled();
  expect(changed).toHaveBeenLastCalledWith({ row: 0, column: null });
  expect(ready).toHaveBeenCalledOnce();
});

it("keeps the logical anchor through resize clamping and uses a newer pan for later resizes", () => {
  const { api, loaded, viewport } = _grid();
  loaded.add(100);
  const changed = vi.fn();
  const { result } = renderHook(() =>
    useGridPosition({ initialPosition: { row: 120, column: "note" }, onPositionChange: changed }),
  );
  vi.mocked(api.ensureIndexVisible).mockImplementation(() => {
    viewport.top = 2000;
  });
  vi.mocked(api.ensureColumnVisible).mockImplementation(() => {
    viewport.left = 0;
  });
  act(() => result.current.firstDataRendered(api));
  expect(changed).not.toHaveBeenCalled();
  act(() => result.current.interrupt());
  viewport.top = 2200;
  loaded.add(110);
  act(() => result.current.reportPosition(api));
  expect(changed).toHaveBeenLastCalledWith({ row: 110, column: null });
  act(() => result.current.resize(api));
  expect(api.ensureIndexVisible).toHaveBeenLastCalledWith(110, "top");
  expect(changed).toHaveBeenCalledOnce();
});

it("resets the row anchor when the grid's filter or sorting changes", () => {
  const { api, loaded, viewport } = _grid();
  loaded.add(120);
  const changed = vi.fn();
  const { result } = renderHook(() =>
    useGridPosition({ initialPosition: { row: 120, column: "note" }, onPositionChange: changed }),
  );
  act(() => result.current.firstDataRendered(api));
  act(() => result.current.resetRow());
  viewport.top = 0;
  act(() => result.current.reportPosition(api));
  act(() => result.current.resize(api));
  expect(api.ensureIndexVisible).toHaveBeenLastCalledWith(0, "top");
  expect(changed).not.toHaveBeenCalled();
});

it("records a pan when cached pixel-range height changes without a grid resize", () => {
  const { api, loaded, viewport } = _grid();
  const changed = vi.fn();
  const { result } = renderHook(() => useGridPosition({ onPositionChange: changed }));
  act(() => result.current.firstDataRendered(api));
  act(() => result.current.interrupt(api));
  viewport.top = 2400;
  viewport.left = 100;
  loaded.add(120);
  vi.spyOn(api, "getVerticalPixelRange").mockReturnValue({ top: 2400, bottom: 2485 });
  act(() => result.current.reportPosition(api));
  expect(changed).toHaveBeenLastCalledWith({ row: 120, column: "note" });
});

it.each(["width", "height"] as const)(
  "keeps the anchor when a %s change reports clamping before resize",
  (dimension) => {
    const { api, loaded, viewport } = _grid(125);
    loaded.add(120);
    loaded.add(100);
    const changed = vi.fn();
    const { result } = renderHook(() => useGridPosition({ onPositionChange: changed }));
    act(() => result.current.firstDataRendered(api));
    act(() => result.current.interrupt(api));
    viewport.top = 2400;
    viewport.left = 100;
    act(() => result.current.reportPosition(api));
    expect(changed).toHaveBeenLastCalledWith({ row: 120, column: "note" });
    changed.mockClear();

    viewport[dimension] = dimension === "width" ? 250 : 500;
    if (dimension === "width") viewport.left = 50;
    else viewport.top = 2000;
    act(() => result.current.reportPosition(api));
    expect(changed).not.toHaveBeenCalled();
    act(() => result.current.resize(api));
    expect(api.ensureIndexVisible).toHaveBeenLastCalledWith(120, "top");
    expect(api.ensureColumnVisible).toHaveBeenLastCalledWith("note", "start");
    expect(changed).not.toHaveBeenCalled();
  },
);

it("accepts a new pan after the viewport changes before its resize callback", () => {
  const { api, loaded, viewport } = _grid();
  loaded.add(120);
  const changed = vi.fn();
  const { result } = renderHook(() =>
    useGridPosition({ initialPosition: { row: 120, column: "note" }, onPositionChange: changed }),
  );
  act(() => result.current.firstDataRendered(api));
  viewport.width = 250;
  act(() => result.current.interrupt(api));
  viewport.left = 0;
  act(() => result.current.reportPosition(api));
  expect(changed).toHaveBeenLastCalledWith({ row: 120, column: null });
  act(() => result.current.resize(api));
  expect(api.ensureColumnVisible).toHaveBeenCalledOnce();
});

it("recovers after a completed pan and a resize round trip with no grid resize callback", () => {
  const { api, viewport } = _grid();
  const changed = vi.fn();
  const { result } = renderHook(() => useGridPosition({ onPositionChange: changed }));
  act(() => result.current.firstDataRendered(api));
  act(() => result.current.interrupt(api));
  viewport.left = 120;
  act(() => result.current.reportPosition(api));
  viewport.left = 150;
  act(() => result.current.scrollEnded(api));
  expect(api.ensureColumnVisible).not.toHaveBeenCalled();
  expect(changed).toHaveBeenLastCalledWith({ row: 0, column: "note" });
  changed.mockClear();

  viewport.left = 50;
  act(() => result.current.reportPosition(api));
  act(() => result.current.scrollEnded(api));
  expect(changed).not.toHaveBeenCalled();
  expect(api.ensureColumnVisible).toHaveBeenLastCalledWith("note", "start");
});

it("ignores delayed layout recovery after newer user input", () => {
  const { api, viewport } = _grid();
  const changed = vi.fn();
  const { result } = renderHook(() => useGridPosition({ onPositionChange: changed }));
  act(() => result.current.firstDataRendered(api));
  act(() => result.current.interrupt(api));
  viewport.left = 150;
  act(() => result.current.scrollEnded(api));
  act(() => result.current.interrupt(api));
  act(() => result.current.recoverPosition(api));
  viewport.left = 0;
  act(() => result.current.reportPosition(api));
  act(() => result.current.scrollEnded(api));
  expect(changed).toHaveBeenLastCalledWith({ row: 0, column: null });
  expect(api.ensureColumnVisible).not.toHaveBeenCalled();
});

it("waits for the last scrolled-to row before preserving a completed pan", () => {
  const { api, loaded, viewport } = _grid();
  const changed = vi.fn();
  const { result } = renderHook(() => useGridPosition({ onPositionChange: changed }));
  act(() => result.current.firstDataRendered(api));
  act(() => result.current.interrupt(api));
  viewport.top = 2400;
  viewport.left = 100;
  act(() => result.current.scrollEnded(api));
  expect(changed).not.toHaveBeenCalled();
  loaded.add(120);
  act(() => result.current.reportPosition(api));
  expect(changed).toHaveBeenLastCalledWith({ row: 120, column: "note" });
  changed.mockClear();

  loaded.add(100);
  viewport.top = 2000;
  act(() => result.current.scrollEnded(api));
  expect(changed).not.toHaveBeenCalled();
  expect(api.ensureIndexVisible).toHaveBeenLastCalledWith(120, "top");
});

function _grid(count = 300) {
  const viewport = { top: 0, left: 0, width: 100, height: 100 };
  const loaded = new Set([0]);
  const api = {
    getGridElement: () => ({ clientWidth: viewport.width, clientHeight: viewport.height }),
    getDisplayedRowCount: () => count,
    isLastRowIndexKnown: () => true,
    setRowCount: vi.fn((value: number) => {
      count = value;
    }),
    getFirstDisplayedRowIndex: () => Math.max(0, Math.floor(viewport.top / 20) - 10),
    getDisplayedRowAtIndex: (row: number) => ({ rowHeight: 20, data: loaded.has(row) ? { c0: row } : undefined }),
    getVerticalPixelRange: () => ({ top: viewport.top, bottom: viewport.top + viewport.height }),
    getHorizontalPixelRange: () => ({ left: viewport.left, right: viewport.left + viewport.width }),
    getDisplayedCenterColumns: () => [
      { getColId: () => "id", getLeft: () => 0, getActualWidth: () => 100 },
      { getColId: () => "note", getLeft: () => 100, getActualWidth: () => 200 },
    ],
    ensureIndexVisible: vi.fn((row: number) => {
      viewport.top = row * 20;
    }),
    ensureColumnVisible: vi.fn(() => {
      viewport.left = 100;
    }),
  } as unknown as GridApi<QueryRow>;
  return { api, viewport, loaded };
}
