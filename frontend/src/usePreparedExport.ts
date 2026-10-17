import { useCallback, useEffect, useRef, useState } from "react";
import type { GridState } from "./queryDatasource";
import type { ExportFormat, ViewerApi } from "./viewerApi";

export type PreparedExport = { url: string; queryId: string; stateKey: string; format: ExportFormat };

/** Track a prepared download across query changes and clipboard requests. */
export function usePreparedExport(api: ViewerApi, resultId: string | undefined, gridState: GridState) {
  const [exporting, setExporting] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const [prepared, setPrepared] = useState<PreparedExport | null>(null);
  const [copied, setCopied] = useState(false);
  const request = useRef<AbortController | null>(null);
  const preparedRef = useRef<PreparedExport | null>(null);
  const linkInputRef = useRef<HTMLInputElement>(null);
  const stateKey = JSON.stringify([resultId, gridState]);

  useEffect(() => () => {
    request.current?.abort();
    preparedRef.current = null;
  }, []);

  const clearPrepared = useCallback(() => {
    preparedRef.current = null;
    setPrepared(null);
    setCopied(false);
  }, []);

  const invalidate = useCallback(() => {
    request.current?.abort();
    request.current = null;
    setExporting(false);
    setError(null);
    clearPrepared();
  }, [clearPrepared]);

  const prepare = useCallback(async (format: ExportFormat) => {
    if (!resultId || request.current) return;
    const controller = new AbortController();
    request.current = controller;
    setExporting(true);
    setError(null);
    clearPrepared();
    try {
      const path = await api.fetchExport(format, resultId, gridState, controller.signal);
      if (controller.signal.aborted) return;
      if (!path.startsWith("/api/") || path.startsWith("//")) throw new Error("Invalid download link.");
      const ready = { url: new URL(path, window.location.href).href, queryId: resultId, stateKey, format };
      preparedRef.current = ready;
      setPrepared(ready);
    } catch (cause) {
      if (!controller.signal.aborted) {
        setError(cause instanceof Error ? cause.message : `Could not export ${format.toUpperCase()}.`);
      }
    } finally {
      if (request.current === controller) {
        request.current = null;
        setExporting(false);
      }
    }
  }, [api, clearPrepared, gridState, resultId, stateKey]);

  const current = prepared && prepared.queryId === resultId && prepared.stateKey === stateKey ? prepared : null;

  const copyLink = useCallback(async () => {
    if (!current || !linkInputRef.current) return;
    const copiedLink = current;
    const input = linkInputRef.current;
    input.focus();
    input.select();
    let succeeded = false;
    try {
      succeeded = document.execCommand("copy");
    } catch {
      succeeded = false;
    }
    if (!succeeded && navigator.clipboard?.writeText) {
      try {
        await navigator.clipboard.writeText(copiedLink.url);
        succeeded = true;
      } catch {
        succeeded = false;
      }
    }
    // Ignore the copy result if a newer query or export replaced this link.
    if (preparedRef.current !== copiedLink) return;
    if (succeeded) {
      setCopied(true);
      setError(null);
    } else {
      input.focus();
      input.select();
      setError("Automatic copy was blocked. The link is selected; press Ctrl+C, then paste it into a browser tab.");
    }
  }, [current]);

  return { exporting, error, prepared: current, copied, linkInputRef, prepare, invalidate, copyLink };
}
