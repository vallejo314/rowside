/**
 * Fractional scroll-anchor tracking for the virtualized JSON reader.
 *
 * Preserves the visible object and fractional offset across width/height
 * resizes and tab visibility toggles while deferring to user scroll input.
 */

import { useCallback, useLayoutEffect, useRef, type UIEvent } from "react";
import type { VirtuosoHandle } from "react-virtuoso";
import type { JsonPosition } from "../viewer/types";

type JsonPositionOptions = {
  initialPosition: JsonPosition | null;
  startRow: number;
  visible: boolean;
  onPositionChange?: (position: JsonPosition) => void;
  onViewportReady?: (element: HTMLElement) => void;
};
type PendingPosition = "restore" | "restore-after-scroll" | "capture" | null;

/**
 * Track and restore a `JsonPosition` anchor across resizes, tab switches, and Virtuoso re-renders.
 *
 * Schedules restore/capture work in `requestAnimationFrame`, ignores scroll
 * events matching its own programmatic scroll adjustments, defers resize
 * restoration until active scrolling settles, and cancels pending restores on
 * `interrupt()`.
 */
function useJsonPosition({
  initialPosition,
  startRow,
  visible,
  onPositionChange,
  onViewportReady,
}: JsonPositionOptions) {
  const virtuosoRef = useRef<VirtuosoHandle>(null);
  const scroller = useRef<HTMLElement | null>(null);
  const anchor = useRef<JsonPosition>(initialPosition ?? { row: startRow, offset: 0 });
  const pending = useRef<PendingPosition>("restore");
  const restoredTop = useRef<number | null>(null);
  const scrolling = useRef(false);
  const viewportReady = useRef(false);
  const reported = useRef<JsonPosition | null>(null);
  const frame = useRef<number | null>(null);
  const task = useRef<() => void>(() => {});
  const size = useRef("");
  const enabled = Boolean(initialPosition || onPositionChange || onViewportReady);

  const refresh = useCallback(() => {
    if (frame.current !== null) return;
    frame.current = requestAnimationFrame(() => {
      frame.current = null;
      task.current();
    });
  }, []);

  const scrollerRef = useCallback(
    (element: HTMLElement | Window | null) => {
      scroller.current = element instanceof HTMLElement ? element : null;
      if (scroller.current) size.current = `${scroller.current.clientWidth}:${scroller.current.clientHeight}`;
      refresh();
    },
    [refresh],
  );

  const interrupt = useCallback(() => {
    pending.current = null;
    restoredTop.current = null;
    const element = scroller.current;
    if (element) size.current = `${element.clientWidth}:${element.clientHeight}`;
  }, []);

  const restoreAfterLayout = useCallback(() => {
    // A keyboard or touch scroll can keep moving after the viewport changes size.
    pending.current = scrolling.current ? "restore-after-scroll" : "restore";
    refresh();
  }, [refresh]);

  useLayoutEffect(() => {
    const emit = (position: JsonPosition) => {
      if (reported.current?.row === position.row && reported.current.offset === position.offset) return;
      reported.current = position;
      onPositionChange?.(position);
    };
    task.current = () => {
      const element = scroller.current;
      if (!enabled || !visible || !element || element.clientHeight === 0 || pending.current === "restore-after-scroll")
        return;
      if (pending.current === "capture") {
        const current = readJsonPosition(element);
        if (!current) return;
        anchor.current = current;
        pending.current = null;
        emit(current);
      } else if (pending.current === "restore") {
        const target = anchor.current;
        const record = element.querySelector<HTMLElement>(`[data-json-row="${target.row}"]`);
        if (!record) {
          virtuosoRef.current?.scrollToIndex({ index: target.row - startRow, align: "start" });
          return;
        }
        const bounds = record.getBoundingClientRect();
        if (bounds.height === 0) return;
        if (target.row === startRow && target.offset === 0) element.scrollTop = 0;
        else {
          const delta = bounds.top - element.getBoundingClientRect().top + target.offset * bounds.height;
          if (Math.abs(delta) > 1) element.scrollTop += delta;
        }
        restoredTop.current = element.scrollTop;
        pending.current = null;
        if (initialPosition) emit(target);
      }
      if (!viewportReady.current) {
        viewportReady.current = true;
        onViewportReady?.(element);
      }
    };
  }, [enabled, visible, initialPosition, startRow, onPositionChange, onViewportReady]);

  useLayoutEffect(() => {
    if (!visible) {
      viewportReady.current = false;
      restoreAfterLayout();
      return;
    }
    refresh();
    const element = scroller.current;
    if (!enabled || !element) return;
    const observer = new ResizeObserver(() => {
      const nextSize = `${element.clientWidth}:${element.clientHeight}`;
      if (size.current === nextSize) return;
      size.current = nextSize;
      restoreAfterLayout();
    });
    observer.observe(element);
    return () => observer.disconnect();
  }, [enabled, visible, refresh, restoreAfterLayout]);

  useLayoutEffect(
    () => () => {
      if (frame.current !== null) cancelAnimationFrame(frame.current);
      frame.current = null;
    },
    [],
  );

  const onScroll = useCallback(
    (event: UIEvent<HTMLElement>) => {
      const element = scroller.current;
      if (!enabled || !visible || !element || event.target !== element) return;
      const nextSize = `${element.clientWidth}:${element.clientHeight}`;
      if (size.current !== nextSize) {
        size.current = nextSize;
        restoreAfterLayout();
        return;
      }
      if (pending.current === null || pending.current === "capture") {
        // A scroll event from our own correction must not replace the saved anchor.
        if (element.scrollTop === restoredTop.current) return;
        restoredTop.current = null;
        pending.current = "capture";
      }
      refresh();
    },
    [enabled, visible, refresh, restoreAfterLayout],
  );

  const onScrollingChange = useCallback(
    (active: boolean) => {
      scrolling.current = active;
      if (!active && pending.current === "restore-after-scroll") {
        pending.current = "restore";
        refresh();
      }
    },
    [refresh],
  );

  return { virtuosoRef, scrollerRef, interrupt, onScroll, onScrollingChange, refresh };
}

/**
 * Measure the first visible `[data-json-row]` element in `scroller`, excluding Virtuoso's upper overscan buffer.
 *
 * Clamps the returned fractional `offset` to `[0, 0.999999]`, or returns `null`
 * if no rendered record intersects the viewport.
 */
function readJsonPosition(scroller: HTMLElement): JsonPosition | null {
  const viewport = scroller.getBoundingClientRect();
  const top = viewport.top;
  for (const element of scroller.querySelectorAll<HTMLElement>("[data-json-row]")) {
    const bounds = element.getBoundingClientRect();
    if (bounds.height <= 0 || bounds.bottom <= top + 1) continue;
    if (bounds.top >= viewport.bottom) return null;
    return {
      row: Number(element.dataset.jsonRow),
      offset: Math.max(0, Math.min(0.999999, Math.round(((top - bounds.top) / bounds.height) * 1e6) / 1e6)),
    };
  }
  return null;
}

export { useJsonPosition, readJsonPosition };
