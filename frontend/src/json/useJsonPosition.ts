import { useCallback, useLayoutEffect, useRef, type UIEvent } from "react";
import type { VirtuosoHandle } from "react-virtuoso";
import type { JsonPosition } from "../viewer/types";

type JsonPositionOptions = {
  initialPosition: JsonPosition | null;
  startRow: number;
  visible: boolean;
  focusOnReady?: boolean;
  onPositionChange?: (position: JsonPosition) => void;
  onViewportReady?: () => void;
};

/** Keep the same fraction of an object in view when its text wraps differently. */
function useJsonPosition({
  initialPosition,
  startRow,
  visible,
  focusOnReady = false,
  onPositionChange,
  onViewportReady,
}: JsonPositionOptions) {
  const virtuosoRef = useRef<VirtuosoHandle>(null);
  const scroller = useRef<HTMLElement | null>(null);
  const anchor = useRef<JsonPosition>(initialPosition ?? { row: startRow, offset: 0 });
  const following = useRef(false);
  const settling = useRef(false);
  const viewportReady = useRef(false);
  const focusPending = useRef(focusOnReady);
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
    following.current = true;
    settling.current = false;
    const element = scroller.current;
    if (element) size.current = `${element.clientWidth}:${element.clientHeight}`;
  }, []);

  useLayoutEffect(() => {
    const emit = (position: JsonPosition) => {
      if (reported.current?.row === position.row && reported.current.offset === position.offset) return;
      reported.current = position;
      onPositionChange?.(position);
    };
    task.current = () => {
      const element = scroller.current;
      if (!enabled || !visible || !element || element.clientHeight === 0) return;
      if (following.current) {
        const current = readJsonPosition(element);
        if (!current) return;
        anchor.current = current;
        emit(current);
        if (settling.current) {
          following.current = false;
          settling.current = false;
        }
      } else {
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
        if (initialPosition) emit(target);
      }
      if (!viewportReady.current) {
        viewportReady.current = true;
        if (focusPending.current) {
          focusPending.current = false;
          element.focus({ preventScroll: true });
        }
        onViewportReady?.();
      }
    };
  }, [enabled, visible, initialPosition, startRow, onPositionChange, onViewportReady]);

  useLayoutEffect(() => {
    if (!visible) {
      viewportReady.current = false;
      following.current = false;
      settling.current = false;
      return;
    }
    refresh();
    const element = scroller.current;
    if (!enabled || !element) return;
    const observer = new ResizeObserver(() => {
      const nextSize = `${element.clientWidth}:${element.clientHeight}`;
      if (size.current !== nextSize) {
        following.current = false;
        settling.current = false;
      }
      size.current = nextSize;
      refresh();
    });
    observer.observe(element);
    return () => observer.disconnect();
  }, [enabled, visible, refresh]);

  useLayoutEffect(
    () => () => {
      if (frame.current !== null) cancelAnimationFrame(frame.current);
      frame.current = null;
    },
    [],
  );

  const onScroll = useCallback(() => refresh(), [refresh]);
  const onScrollEnd = useCallback((event: UIEvent<HTMLElement>) => {
    if (event.target !== scroller.current) return;
    // Virtuoso may still be rendering the destination after a large jump.
    if (following.current) settling.current = true;
    task.current();
  }, []);

  return { virtuosoRef, scrollerRef, interrupt, onScroll, onScrollEnd, refresh };
}

/** Measure the first visible object, excluding Virtuoso's buffered rows. */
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
