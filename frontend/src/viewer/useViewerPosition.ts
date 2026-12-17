import { useCallback, useLayoutEffect, useRef } from "react";
import type { ViewerController } from "./ViewerController";
import type { GridPosition } from "./types";

type ViewerPositionOptions = { viewer: ViewerController; generation: number; resultId?: string; enabled: boolean };

/** Keep the outer reader's position as a fraction of its scrollable height. */
function useViewerPosition({ viewer, generation, resultId, enabled }: ViewerPositionOptions) {
  const mainRef = useRef<HTMLElement>(null);
  const previousRange = useRef(0);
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
    previousRange.current = main.scrollHeight - main.clientHeight;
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
    const range = main.scrollHeight - main.clientHeight;
    const shrank = range < previousRange.current;
    previousRange.current = range;
    if (range <= 0) return;
    const { position } = viewer.getSnapshot();
    // A resize can clamp the page and fire scroll before ResizeObserver runs.
    if (position && shrank && main.scrollTop >= range - 1) {
      restorePage();
      return;
    }
    const page = readPagePosition(main);
    if (!position && page === 0) return;
    // Keep the original fraction when the browser rounds a restored offset.
    if (position && Math.abs(main.scrollTop - pageScrollTop(main, position.page)) < 1) return;
    viewer.observePosition({ ...(position ?? { row: 0, column: null }), page }, generation, resultId);
  }, [enabled, generation, resultId, restorePage, viewer]);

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
