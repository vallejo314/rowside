import { useCallback, useLayoutEffect, useRef } from "react";
import type { ViewerController } from "./ViewerController";
import type { GridPosition } from "./types";

type ViewerPositionOptions = { viewer: ViewerController; generation: number; resultId?: string; enabled: boolean };

/** Keep the outer reader's position as a fraction of its scrollable height. */
function useViewerPosition({ viewer, generation, resultId, enabled }: ViewerPositionOptions) {
  const mainRef = useRef<HTMLElement>(null);
  const restorePage = useCallback(() => {
    const main = mainRef.current;
    const state = viewer.getSnapshot();
    if (
      !enabled ||
      !main ||
      !state.position ||
      state.gridGeneration !== generation ||
      state.queryResult?.resultId !== resultId
    )
      return;
    main.scrollTop = pageScrollTop(main, state.position.page);
  }, [enabled, generation, resultId, viewer]);

  useLayoutEffect(() => {
    const main = mainRef.current;
    if (!enabled || !main || typeof ResizeObserver === "undefined") return;
    const observer = new ResizeObserver(restorePage);
    observer.observe(main);
    const query = main.querySelector(".viewer__query");
    if (query) observer.observe(query);
    return () => observer.disconnect();
  }, [enabled, restorePage]);

  const onPageScroll = useCallback(() => {
    const main = mainRef.current;
    if (!enabled || !main || !resultId) return;
    const state = viewer.getSnapshot();
    const page = readPagePosition(main);
    if (!state.position && page === 0) return;
    viewer.observePosition({ ...(state.position ?? { row: 0, column: null }), page }, generation, resultId);
  }, [enabled, generation, resultId, viewer]);

  const onGridPositionChange = useCallback(
    (position: GridPosition) => {
      if (!enabled || !resultId) return;
      viewer.observePosition({ ...position, page: viewer.getSnapshot().position?.page ?? 0 }, generation, resultId);
    },
    [enabled, generation, resultId, viewer],
  );

  return { mainRef, onPageScroll, onGridPositionChange, restorePage };
}

function readPagePosition(element: HTMLElement): number {
  const range = element.scrollHeight - element.clientHeight;
  return range > 0 ? Math.max(0, Math.min(1, element.scrollTop / range)) : 0;
}

function pageScrollTop(element: HTMLElement, fraction: number): number {
  return fraction * Math.max(0, element.scrollHeight - element.clientHeight);
}

export { useViewerPosition, readPagePosition, pageScrollTop };
