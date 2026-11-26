// @vitest-environment jsdom
import { afterEach, expect, it, vi } from "vitest";
import { readJsonPosition } from "./useJsonPosition";

afterEach(() => vi.restoreAllMocks());

it("uses the first visible object rather than a buffered object above the viewport", () => {
  const scroller = _element(100, 400);
  scroller.append(_element(0, 90, 80), _element(80, 200, 81), _element(280, 200, 82));
  expect(readJsonPosition(scroller)).toEqual({ row: 81, offset: 0.1 });
});

it("does not report a probe or buffered object below the viewport", () => {
  const scroller = _element(100, 400);
  scroller.append(_element(600, 100, 85));
  expect(readJsonPosition(scroller)).toBeNull();
});

it("keeps an object at the beginning of a window at offset zero", () => {
  const scroller = _element(100, 400);
  scroller.append(_element(120, 200, 75));
  expect(readJsonPosition(scroller)).toEqual({ row: 75, offset: 0 });
});

function _element(top: number, height: number, row?: number): HTMLElement {
  const element = document.createElement("div");
  vi.spyOn(element, "getBoundingClientRect").mockReturnValue(new DOMRect(0, top, 300, height));
  if (row !== undefined) element.dataset.jsonRow = String(row);
  return element;
}
