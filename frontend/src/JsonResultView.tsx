import { json } from "@codemirror/lang-json";
import CodeMirror, { EditorView, type ViewUpdate } from "@uiw/react-codemirror";
import { useCallback, useEffect, useMemo, useRef, useState } from "react";
import { formatJsonPage, INVALID_JSON_RECORD_MESSAGE, validateJsonRecords, type FetchJsonPage } from "./jsonResultApi";
import { EMPTY_JSON_WINDOW, JSON_PAGE_SIZE, jsonRowOffset, mergeJsonPage, type JsonDirection, type JsonWindow } from "./jsonResultWindow";
import { EXPIRED_RESULT_MESSAGE, type GridState } from "./queryDatasource";

const SCROLL_THRESHOLD = 200;
const JSON_EXTENSIONS = [
  json(),
  EditorView.lineWrapping,
  EditorView.contentAttributes.of({ "aria-label": "JSON result", tabindex: "0" }),
];

type JsonResultViewProps = {
  resultId: string;
  gridState: GridState;
  mode: "light" | "dark";
  visible: boolean;
  fetchJson: FetchJsonPage;
};

type PageTarget = { direction: JsonDirection; startRow: number; endRow: number };
type ScrollAnchor =
  | { kind: "row"; oldTop: number; scrollTop: number; newPosition: number }
  | { kind: "edge"; edge: "top" | "bottom" };

/** Fetch adjacent JSON pages as the reader scrolls through a bounded editor window. */
export function JsonResultView({ resultId, gridState, mode, visible, fetchJson }: JsonResultViewProps) {
  const [jsonWindow, setJsonWindow] = useState<JsonWindow>(EMPTY_JSON_WINDOW);
  const [target, setTarget] = useState<PageTarget | null>({ direction: "next", startRow: 0, endRow: JSON_PAGE_SIZE });
  const [failedTarget, setFailedTarget] = useState<PageTarget | null>(null);
  const [error, setError] = useState<string | null>(null);
  const editor = useRef<EditorView | null>(null);
  const [editorReady, setEditorReady] = useState(false);
  const anchor = useRef<ScrollAnchor | null>(null);
  const lastScrollTop = useRef(0);
  const scrollFrame = useRef<number | null>(null);
  const formattedRows = useMemo(() => formatJsonPage(jsonWindow.records), [jsonWindow.records]);

  useEffect(() => {
    if (!visible || !target) return;
    const controller = new AbortController();
    const request = { result_id: resultId, start_row: target.startRow, end_row: target.endRow, ...gridState };
    void fetchJson(request, controller.signal)
      .then((page) => {
        if (controller.signal.aborted) return;
        validateJsonRecords(page.records);
        const merged = mergeJsonPage(jsonWindow, page, target.direction);
        const view = editor.current;
        if (view && page.records.length > 0) {
          if (merged.anchor) {
            const oldPosition = jsonRowOffset(jsonWindow.records, merged.anchor.oldIndex);
            anchor.current = {
              kind: "row",
              oldTop: view.lineBlockAt(oldPosition).top,
              scrollTop: view.scrollDOM.scrollTop,
              newPosition: jsonRowOffset(merged.window.records, merged.anchor.newIndex),
            };
          } else if (jsonWindow.records.length > 0) {
            anchor.current = { kind: "edge", edge: target.direction === "next" ? "top" : "bottom" };
          }
        }
        setJsonWindow(merged.window);
        setError(null);
        setTarget(null);
      })
      .catch((reason: unknown) => {
        if (controller.signal.aborted) return;
        setError(reason instanceof Error ? reason.message : "Could not load JSON rows.");
        setFailedTarget(target);
        setTarget(null);
      });
    return () => controller.abort();
  }, [visible, target, resultId, gridState, fetchJson, jsonWindow]);

  /** Restore the visible line after a page is added or an older page is evicted. */
  const onEditorUpdate = useCallback((update: ViewUpdate) => {
    if (!update.docChanged || !anchor.current) return;
    const saved = anchor.current;
    anchor.current = null;
    if (scrollFrame.current !== null) cancelAnimationFrame(scrollFrame.current);
    scrollFrame.current = requestAnimationFrame(() => {
      const view = update.view;
      if (saved.kind === "edge") {
        view.scrollDOM.scrollTop = saved.edge === "top" ? 0 : view.scrollDOM.scrollHeight;
      } else {
        view.scrollDOM.scrollTop = saved.scrollTop + view.lineBlockAt(saved.newPosition).top - saved.oldTop;
      }
      lastScrollTop.current = view.scrollDOM.scrollTop;
      scrollFrame.current = null;
    });
  }, []);

  useEffect(() => () => {
    if (scrollFrame.current !== null) cancelAnimationFrame(scrollFrame.current);
  }, []);

  useEffect(() => {
    const view = editor.current;
    if (!view || !editorReady || !visible) return;
    const scroller = view.scrollDOM;
    const requestAroundViewport = (direction: JsonDirection) => {
      if (target || error || anchor.current || scrollFrame.current !== null) return;
      if (direction === "next") {
        const end = jsonWindow.startRow + jsonWindow.records.length;
        if (jsonWindow.endRow === null || end < jsonWindow.endRow) {
          setTarget({ direction, startRow: end, endRow: end + JSON_PAGE_SIZE });
        }
      } else if (jsonWindow.startRow > 0) {
        const start = Math.max(0, jsonWindow.startRow - JSON_PAGE_SIZE);
        setTarget({ direction, startRow: start, endRow: jsonWindow.startRow });
      }
    };
    const nearBottom = () => scroller.scrollHeight - scroller.scrollTop - scroller.clientHeight < SCROLL_THRESHOLD;
    const onScroll = () => {
      const previous = lastScrollTop.current;
      lastScrollTop.current = scroller.scrollTop;
      if (scroller.scrollTop > previous + 1 && nearBottom()) requestAroundViewport("next");
      else if (scroller.scrollTop < previous - 1 && scroller.scrollTop < SCROLL_THRESHOLD) requestAroundViewport("previous");
    };
    const onWheel = (event: WheelEvent) => {
      if (event.deltaY > 0 && nearBottom()) requestAroundViewport("next");
      else if (event.deltaY < 0 && scroller.scrollTop < SCROLL_THRESHOLD) requestAroundViewport("previous");
    };
    scroller.addEventListener("scroll", onScroll);
    scroller.addEventListener("wheel", onWheel, { passive: true });
    return () => {
      scroller.removeEventListener("scroll", onScroll);
      scroller.removeEventListener("wheel", onWheel);
    };
  }, [editorReady, visible, target, error, jsonWindow]);

  const onCreateEditor = useCallback((view: EditorView) => {
    editor.current = view;
    setEditorReady(true);
  }, []);

  function retryPage() {
    if (!failedTarget) return;
    setError(null);
    setTarget(failedTarget);
    setFailedTarget(null);
  }

  const end = jsonWindow.startRow + jsonWindow.records.length;
  const rangeLabel = jsonWindow.records.length === 0
    ? "No rows"
    : `Rows ${jsonWindow.startRow + 1}–${end}`;

  return (
    <section className="viewer__json" aria-label="SQL result as JSON">
      <div className="viewer__json-header">
        <span>{target && jsonWindow.records.length === 0 ? "JSON result" : rangeLabel}</span>
        {target && visible && <span role="status">Loading JSON…</span>}
      </div>
      {error && (
        <p className="viewer__error" role="alert">
          {error}
          {error !== EXPIRED_RESULT_MESSAGE && error !== INVALID_JSON_RECORD_MESSAGE && <button type="button" onClick={retryPage}>Retry</button>}
        </p>
      )}
      <CodeMirror
        value={formattedRows}
        extensions={JSON_EXTENSIONS}
        theme={mode}
        readOnly
        editable={false}
        onCreateEditor={onCreateEditor}
        onUpdate={onEditorUpdate}
        basicSetup={{ lineNumbers: true, foldGutter: true, highlightActiveLine: false, highlightActiveLineGutter: false }}
      />
    </section>
  );
}
