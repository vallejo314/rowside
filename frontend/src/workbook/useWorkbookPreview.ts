/** Worksheet preview-window loader hook for `WorkbookPicker`. */

import { useEffect, useState } from "react";
import { WORKBOOK_PREVIEW_COLUMNS, WORKBOOK_PREVIEW_ROWS } from "./types";
import type { CellRectangle, WorkbookApi, WorkbookPreview } from "./types";

type PreviewOptions = {
  api: Pick<WorkbookApi, "preview">;
  sheetId: string;
  windowStart: Pick<CellRectangle, "top" | "left">;
};

/**
 * Fetch a `WORKBOOK_PREVIEW_ROWS` by `WORKBOOK_PREVIEW_COLUMNS` cell window at `windowStart` on `sheetId`.
 *
 * Aborts stale requests on sheet or window changes, hides outdated preview or
 * error snapshots immediately when the window key changes, and exposes `retry()`.
 */
function useWorkbookPreview({ api, sheetId, windowStart }: PreviewOptions) {
  const [preview, setPreview] = useState<{ key: string; result: WorkbookPreview } | null>(null);
  const [error, setError] = useState<{ key: string; message: string } | null>(null);
  const [attempt, setAttempt] = useState(0);
  const windowKey = JSON.stringify([sheetId, windowStart, attempt]);

  useEffect(() => {
    if (!sheetId) return;
    const controller = new AbortController();
    void Promise.resolve()
      .then(async () => {
        if (controller.signal.aborted) return;
        const result = await api.preview(
          { sheet_id: sheetId, ...windowStart, rows: WORKBOOK_PREVIEW_ROWS, columns: WORKBOOK_PREVIEW_COLUMNS },
          controller.signal,
        );
        if (!controller.signal.aborted) {
          setPreview({ key: windowKey, result });
          setError(null);
        }
      })
      .catch((failure: unknown) => {
        if (!controller.signal.aborted) {
          setError({
            key: windowKey,
            message: failure instanceof Error ? failure.message : "Could not read the workbook.",
          });
        }
      });
    return () => controller.abort();
  }, [api, sheetId, windowStart, windowKey]);

  return {
    preview: preview?.key === windowKey ? preview.result : null,
    error: error?.key === windowKey ? error.message : null,
    retry: () => setAttempt((value) => value + 1),
  };
}

export { useWorkbookPreview };
