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

function _grid(count = 300) {
  const viewport = { top: 0, left: 0 };
  const loaded = new Set([0]);
  const api = {
    getDisplayedRowCount: () => count,
    isLastRowIndexKnown: () => true,
    setRowCount: vi.fn((value: number) => {
      count = value;
    }),
    getFirstDisplayedRowIndex: () => Math.max(0, Math.floor(viewport.top / 20) - 10),
    getDisplayedRowAtIndex: (row: number) => ({ rowHeight: 20, data: loaded.has(row) ? { c0: row } : undefined }),
    getVerticalPixelRange: () => ({ top: viewport.top, bottom: viewport.top + 100 }),
    getHorizontalPixelRange: () => ({ left: viewport.left, right: viewport.left + 100 }),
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
