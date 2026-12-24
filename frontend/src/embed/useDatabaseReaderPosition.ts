/**
 * Database reader scroll and position tracking across compact outer scrolling and Table/JSON panes.
 */

import { useCallback, useLayoutEffect, useRef, type SyntheticEvent } from "react";
import type { DatabaseReadingPosition, RecoveryRevision } from "../database/types";
import type { GridPosition, JsonPosition } from "../viewer/types";
import { pageScrollTop, readPagePosition } from "../viewer/useViewerPosition";
import { recoveryRevision } from "./databaseRecovery";

type PositionOptions = {
  key: string;
  enabled: boolean;
  compact: boolean;
  getPagePosition: () => number | null;
  observe: (position: Partial<DatabaseReadingPosition>, revision?: RecoveryRevision) => void;
};

const SCROLL_KEYS = new Set([
  "ArrowUp",
  "ArrowDown",
  "ArrowLeft",
  "ArrowRight",
  "PageUp",
  "PageDown",
  "Home",
  "End",
  " ",
]);

/**
 * Track and restore outer compact-page scroll plus Table/JSON bookmarks for one database result `key`.
 *
 * Timestamps user scroll/pointer/keyboard input via `noteInput` so passive
 * resize callbacks and programmatic scroll restorations do not emit checkpoints
 * or overwrite newer bookmarks. Once the user manually scrolls the outer page
 * for `key`, explicit `restorePage()` calls stop overriding it (while
 * `ResizeObserver` continues syncing to the latest saved page position).
 */
function useDatabaseReaderPosition({ key, enabled, compact, getPagePosition, observe }: PositionOptions) {
  const mainRef = useRef<HTMLElement>(null);
  const contentRef = useRef<HTMLDivElement>(null);
  const activeKey = useRef<string | null>(null);
  const input = useRef<{ pane?: RecoveryRevision; page?: RecoveryRevision }>({});
  const lastManualPage = useRef<string | null>(null);
  const programmaticPage = useRef<{ key: string; top: number } | null>(null);

  const applyPage = useCallback(() => {
    const main = mainRef.current;
    if (!main || !compact || activeKey.current !== key) return;
    const fraction = getPagePosition();
    if (fraction === null) return;
    const top = pageScrollTop(main, fraction);
    if (Math.abs(top - main.scrollTop) < 1) return;
    main.scrollTop = top;
    programmaticPage.current = { key, top: main.scrollTop };
  }, [compact, getPagePosition, key]);

  useLayoutEffect(() => {
    if (!enabled || activeKey.current !== key) input.current = {};
    activeKey.current = enabled ? key : null;
    if (lastManualPage.current !== key) lastManualPage.current = null;
    const main = mainRef.current;
    const content = contentRef.current;
    if (!enabled || !compact || !main) return;
    applyPage();
    if (typeof ResizeObserver === "undefined") return;
    const resize = new ResizeObserver(applyPage);
    resize.observe(main);
    if (content) resize.observe(content);
    return () => resize.disconnect();
  }, [applyPage, compact, enabled, key]);

  function noteInput(event: SyntheticEvent<HTMLElement>) {
    if (activeKey.current !== key || !(event.target instanceof Element) || !event.currentTarget.contains(event.target))
      return;
    if (event.nativeEvent instanceof KeyboardEvent && !SCROLL_KEYS.has(event.nativeEvent.key)) return;
    const revision = recoveryRevision();
    input.current.page = revision;
    if (event.target.closest(".viewer__result-pane")) input.current.pane = revision;
  }

  function observePage(event: SyntheticEvent<HTMLElement>) {
    const main = mainRef.current;
    if (!main || !compact || activeKey.current !== key || event.target !== main) return;
    const expected = programmaticPage.current;
    programmaticPage.current = null;
    if (expected?.key === key && Math.abs(main.scrollTop - expected.top) < 1) return;
    if (!input.current.page) return;
    lastManualPage.current = key;
    observe({ pagePosition: readPagePosition(main) }, input.current.page);
  }

  function restorePage() {
    if (lastManualPage.current !== key) applyPage();
  }

  function observeTable(position: GridPosition) {
    if (activeKey.current === key) observe({ tablePosition: position }, input.current.pane);
  }

  function observeJson(position: JsonPosition, authored = false) {
    if (activeKey.current === key)
      observe({ jsonPosition: position }, authored ? recoveryRevision() : input.current.pane);
  }

  return { mainRef, contentRef, noteInput, observePage, restorePage, observeTable, observeJson };
}

export { useDatabaseReaderPosition };
